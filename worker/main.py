"""Independent background worker that periodically checks monitored services.

Success-status policy:
- HTTP 200-299 -> UP
- HTTP 300-399 -> DOWN (redirects are intentionally NOT followed to avoid SSRF)
- All other HTTP codes, timeouts, connection errors, or blocked targets -> DOWN
"""

from dataclasses import dataclass
from datetime import datetime
import logging
import signal
import threading
import time
from typing import Optional

import httpx
from sqlalchemy import inspect
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlmodel import Session, select

from app.config import get_settings
from app.database import dispose_engine, get_engine
from app.models import CheckResult, MonitoredService, utc_now
from app.security import UnsafeURLError, validate_service_url

MAX_ERROR_LENGTH = 500
USER_AGENT = "MiniOps-HealthChecker/1.0"
STARTUP_RETRY_SECONDS = 5
REQUIRED_TABLES = (MonitoredService.__tablename__, CheckResult.__tablename__)
logger = logging.getLogger("miniops.worker")

_stop_event = threading.Event()


def _truncate_error(message: str) -> str:
    cleaned = message.strip()
    if len(cleaned) <= MAX_ERROR_LENGTH:
        return cleaned
    return cleaned[: MAX_ERROR_LENGTH - 3] + "..."


def _handle_shutdown_signal(signum: int, _frame: object) -> None:
    """Request graceful shutdown when SIGTERM or SIGINT is received."""
    signal_name = signal.Signals(signum).name
    logger.info("Received %s; shutting down after current operation.", signal_name)
    _stop_event.set()


def _is_success_status(status_code: int) -> bool:
    """Treat only HTTP 2xx responses as healthy (UP)."""
    return 200 <= status_code < 300


@dataclass(frozen=True)
class ServiceTarget:
    """Plain detached representation of an enabled service loaded from the DB."""

    id: int
    name: str
    url: str


@dataclass(frozen=True)
class CheckOutcome:
    """Plain Python check result returned without exposing ORM instances."""

    service_id: int
    is_up: bool
    status_code: Optional[int]
    response_time_ms: Optional[float]
    error_message: Optional[str]
    checked_at: datetime


def check_service(
    service: ServiceTarget | MonitoredService,
    client: httpx.Client,
) -> CheckOutcome:
    """Perform one SSRF-checked streaming HTTP GET request and return a CheckOutcome."""
    if service.id is None:
        raise ValueError("Cannot store check result for a service without an ID.")

    checked_at = utc_now()

    # Re-validate URL and resolved IPs right before sending the HTTP request.
    try:
        validated_url = validate_service_url(service.url, resolve_dns=True)
    except UnsafeURLError as exc:
        logger.warning(
            "Blocked health check for service id=%s name=%s: %s",
            service.id,
            service.name,
            exc,
        )
        return CheckOutcome(
            service_id=service.id,
            is_up=False,
            status_code=None,
            response_time_ms=None,
            error_message=_truncate_error(f"URL validation blocked: {exc}"),
            checked_at=checked_at,
        )

    start_time = time.perf_counter()
    try:
        # Stream only response headers so we can read status_code and close
        # the connection immediately without downloading the full response body.
        with client.stream("GET", validated_url) as response:
            elapsed_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
            status_code = response.status_code

        if _is_success_status(status_code):
            return CheckOutcome(
                service_id=service.id,
                is_up=True,
                status_code=status_code,
                response_time_ms=elapsed_ms,
                error_message=None,
                checked_at=checked_at,
            )

        if 300 <= status_code < 400:
            error_message = (
                f"Redirect response (HTTP {status_code}) was not followed"
            )
        else:
            error_message = f"Unexpected HTTP status {status_code}"

        return CheckOutcome(
            service_id=service.id,
            is_up=False,
            status_code=status_code,
            response_time_ms=elapsed_ms,
            error_message=error_message,
            checked_at=checked_at,
        )

    except httpx.TimeoutException:
        elapsed_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
        return CheckOutcome(
            service_id=service.id,
            is_up=False,
            status_code=None,
            response_time_ms=elapsed_ms,
            error_message="Request timed out",
            checked_at=checked_at,
        )
    except httpx.RequestError as exc:
        elapsed_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
        return CheckOutcome(
            service_id=service.id,
            is_up=False,
            status_code=None,
            response_time_ms=elapsed_ms,
            error_message=_truncate_error(f"Connection error: {exc}"),
            checked_at=checked_at,
        )
    except Exception as exc:  # Defensive boundary so one target never stops the loop
        elapsed_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
        logger.exception("Unexpected error checking service id=%s", service.id)
        return CheckOutcome(
            service_id=service.id,
            is_up=False,
            status_code=None,
            response_time_ms=elapsed_ms,
            error_message=_truncate_error(f"Unexpected error: {exc}"),
            checked_at=checked_at,
        )


def _load_enabled_services() -> Optional[list[ServiceTarget]]:
    """Fetch enabled services as plain values so no ORM objects leave the session."""
    try:
        with Session(get_engine()) as session:
            statement = (
                select(
                    MonitoredService.id,
                    MonitoredService.name,
                    MonitoredService.url,
                )
                .where(MonitoredService.enabled.is_(True))
                .order_by(MonitoredService.id.asc())
            )
            rows = session.exec(statement).all()
            return [
                ServiceTarget(id=service_id, name=name, url=url)
                for service_id, name, url in rows
                if service_id is not None
            ]
    except SQLAlchemyError as exc:
        logger.error("Database error while fetching enabled services: %s", exc)
        return None


def _save_check_result(outcome: CheckOutcome) -> bool:
    """Persist one check outcome, keeping the CheckResult ORM instance inside the session."""
    record = CheckResult(
        service_id=outcome.service_id,
        is_up=outcome.is_up,
        status_code=outcome.status_code,
        response_time_ms=outcome.response_time_ms,
        error_message=outcome.error_message,
        checked_at=outcome.checked_at,
    )
    try:
        with Session(get_engine()) as session:
            session.add(record)
            session.commit()
        return True
    except IntegrityError:
        logger.warning(
            "Skipped saving check result for service id=%s (service may have been deleted).",
            outcome.service_id,
        )
        return False
    except SQLAlchemyError as exc:
        logger.error(
            "Database error while saving check result for service id=%s: %s",
            outcome.service_id,
            exc,
        )
        return False


def run_check_cycle(timeout_seconds: float) -> None:
    """Check all enabled services once using a shared HTTPX client."""
    services = _load_enabled_services()
    if services is None:
        return

    if not services:
        logger.debug("No enabled services registered; skipping check cycle.")
        return

    up_count = 0
    down_count = 0

    with httpx.Client(
        timeout=httpx.Timeout(timeout_seconds),
        follow_redirects=False,
        headers={"User-Agent": USER_AGENT},
    ) as client:
        for service in services:
            if _stop_event.is_set():
                logger.info("Stop requested; ending current check cycle early.")
                break

            outcome = check_service(service, client)
            saved = _save_check_result(outcome)

            if outcome.is_up:
                up_count += 1
            else:
                down_count += 1

            status_label = "UP" if outcome.is_up else "DOWN"
            logger.info(
                "service_id=%s name=%r status=%s code=%s latency_ms=%s saved=%s error=%s",
                service.id,
                service.name,
                status_label,
                outcome.status_code,
                outcome.response_time_ms,
                saved,
                outcome.error_message,
            )

    logger.info("Cycle complete: up=%d down=%d total=%d", up_count, down_count, up_count + down_count)


def _wait_for_database_tables() -> bool:
    """Wait until required database tables exist; return False if stopped."""
    while not _stop_event.is_set():
        try:
            existing_tables = set(inspect(get_engine()).get_table_names())
            missing_tables = [
                table_name for table_name in REQUIRED_TABLES if table_name not in existing_tables
            ]
            if not missing_tables:
                return True

            logger.warning(
                "Required database tables not ready yet (missing: %s). Retrying in %ss.",
                ", ".join(missing_tables),
                STARTUP_RETRY_SECONDS,
            )
        except SQLAlchemyError as exc:
            logger.warning(
                "Database not ready during worker startup (%s). Retrying in %ss.",
                exc,
                STARTUP_RETRY_SECONDS,
            )

        _stop_event.wait(timeout=STARTUP_RETRY_SECONDS)
    return False


def main() -> None:
    """Entrypoint for the MiniOps background health-check worker."""
    settings = get_settings()
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )

    signal.signal(signal.SIGTERM, _handle_shutdown_signal)
    signal.signal(signal.SIGINT, _handle_shutdown_signal)

    interval = settings.check_interval_seconds
    timeout = settings.request_timeout_seconds
    logger.info(
        "Starting MiniOps worker (interval=%ss, timeout=%ss, redirects=disabled).",
        interval,
        timeout,
    )

    try:
        if not _wait_for_database_tables():
            return

        while not _stop_event.is_set():
            cycle_start = time.monotonic()
            run_check_cycle(timeout_seconds=timeout)

            # Subtract cycle duration so checks stay close to the configured interval.
            elapsed = time.monotonic() - cycle_start
            sleep_for = max(0.0, interval - elapsed)
            _stop_event.wait(timeout=sleep_for)
    finally:
        dispose_engine()
        logger.info("MiniOps worker shutdown complete.")


if __name__ == "__main__":
    main()
