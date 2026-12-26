"""FastAPI entrypoint for the MiniOps monitoring API."""

from contextlib import asynccontextmanager
import logging

from fastapi import Depends, FastAPI, HTTPException, Query, Response, status
from sqlmodel import Session, select

from app.config import get_settings
from app.database import (
    check_database_connection,
    dispose_engine,
    get_session,
    init_db,
)
from app.models import CheckResult, MonitoredService
from app.schemas import CheckResultRead, ServiceCreate, ServiceRead, ServiceUpdate

settings = get_settings()
logging.basicConfig(
    level=settings.log_level.upper(),
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("miniops.api")


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Initialize database tables on startup and dispose connections on shutdown."""
    logger.info("Initializing MiniOps API database schema...")
    init_db()
    logger.info("MiniOps API startup complete.")
    try:
        yield
    finally:
        dispose_engine()
        logger.info("MiniOps API shutdown complete.")


app = FastAPI(
    title="MiniOps API",
    description=(
        "REST API for registering websites/APIs and reviewing periodic "
        "health-check results collected by the MiniOps worker."
    ),
    version="1.0.0",
    lifespan=lifespan,
)


def _get_service_or_404(session: Session, service_id: int) -> MonitoredService:
    service = session.get(MonitoredService, service_id)
    if service is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Service with id {service_id} was not found.",
        )
    return service


@app.get("/health", tags=["Health"])
def health_check() -> dict[str, str]:
    """Liveness endpoint: confirms the API process is running."""
    return {"status": "ok"}


@app.get("/ready", tags=["Health"])
def readiness_check() -> dict[str, str]:
    """Readiness endpoint: verifies database connectivity."""
    if not check_database_connection():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        )
    return {"status": "ready", "database": "reachable"}


@app.post(
    "/api/v1/services",
    response_model=ServiceRead,
    status_code=status.HTTP_201_CREATED,
    tags=["Services"],
)
def create_service(
    payload: ServiceCreate,
    session: Session = Depends(get_session),
) -> MonitoredService:
    """Register a new website or API endpoint for monitoring."""
    service = MonitoredService(
        name=payload.name,
        url=payload.url,
        enabled=payload.enabled,
    )
    session.add(service)
    session.commit()
    session.refresh(service)
    logger.info("Registered service id=%s name=%s", service.id, service.name)
    return service


@app.get(
    "/api/v1/services",
    response_model=list[ServiceRead],
    tags=["Services"],
)
def list_services(
    session: Session = Depends(get_session),
) -> list[MonitoredService]:
    """Return all registered services ordered by ID."""
    statement = select(MonitoredService).order_by(MonitoredService.id.asc())
    return list(session.exec(statement).all())


@app.get(
    "/api/v1/services/{service_id}",
    response_model=ServiceRead,
    tags=["Services"],
)
def get_service(
    service_id: int,
    session: Session = Depends(get_session),
) -> MonitoredService:
    """Retrieve a single registered service by ID."""
    return _get_service_or_404(session, service_id)


@app.patch(
    "/api/v1/services/{service_id}",
    response_model=ServiceRead,
    tags=["Services"],
)
def update_service(
    service_id: int,
    payload: ServiceUpdate,
    session: Session = Depends(get_session),
) -> MonitoredService:
    """Update a service's name, URL, or enabled state."""
    service = _get_service_or_404(session, service_id)
    updates = payload.model_dump(exclude_unset=True)

    # Reject explicit null values for non-nullable columns.
    for field_name in ("name", "url", "enabled"):
        if field_name in updates and updates[field_name] is None:
            raise HTTPException(
                status_code=422,
                detail=f"Field '{field_name}' cannot be null.",
            )

    for field_name, value in updates.items():
        setattr(service, field_name, value)

    session.add(service)
    session.commit()
    session.refresh(service)
    logger.info("Updated service id=%s fields=%s", service.id, sorted(updates.keys()))
    return service


@app.delete(
    "/api/v1/services/{service_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    tags=["Services"],
)
def delete_service(
    service_id: int,
    session: Session = Depends(get_session),
) -> Response:
    """Delete a monitored service and its associated check history."""
    service = _get_service_or_404(session, service_id)
    session.delete(service)
    session.commit()
    logger.info("Deleted service id=%s", service_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.get(
    "/api/v1/services/{service_id}/checks",
    response_model=list[CheckResultRead],
    tags=["Checks"],
)
def list_service_checks(
    service_id: int,
    limit: int = Query(default=20, ge=1, le=200, description="Maximum results to return."),
    session: Session = Depends(get_session),
) -> list[CheckResult]:
    """Return health-check history for one service, newest records first."""
    _get_service_or_404(session, service_id)
    statement = (
        select(CheckResult)
        .where(CheckResult.service_id == service_id)
        .order_by(CheckResult.checked_at.desc(), CheckResult.id.desc())
        .limit(limit)
    )
    return list(session.exec(statement).all())
