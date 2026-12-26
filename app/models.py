"""SQLModel database tables for MiniOps."""

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Boolean, Column, DateTime, Float, ForeignKey, Integer, String
from sqlmodel import Field, Relationship, SQLModel


def utc_now() -> datetime:
    """Return the current timestamp explicitly in UTC."""
    return datetime.now(timezone.utc)


class MonitoredService(SQLModel, table=True):
    """Represents a registered website or API endpoint to monitor."""

    __tablename__ = "monitored_services"

    id: Optional[int] = Field(default=None, primary_key=True)
    name: str = Field(max_length=120, index=True, nullable=False)
    url: str = Field(max_length=2048, nullable=False)
    enabled: bool = Field(
        default=True,
        sa_column=Column(Boolean, nullable=False, default=True),
    )
    created_at: datetime = Field(
        default_factory=utc_now,
        sa_column=Column(DateTime(timezone=True), nullable=False, default=utc_now),
    )

    check_results: list["CheckResult"] = Relationship(
        back_populates="service",
        sa_relationship_kwargs={
            "cascade": "all, delete-orphan",
            "passive_deletes": True,
        },
    )


class CheckResult(SQLModel, table=True):
    """Stores the outcome of one HTTP health check for a monitored service."""

    __tablename__ = "check_results"

    id: Optional[int] = Field(default=None, primary_key=True)
    service_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("monitored_services.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        )
    )
    is_up: bool = Field(sa_column=Column(Boolean, nullable=False))
    status_code: Optional[int] = Field(default=None, sa_column=Column(Integer, nullable=True))
    response_time_ms: Optional[float] = Field(
        default=None,
        sa_column=Column(Float, nullable=True),
    )
    error_message: Optional[str] = Field(
        default=None,
        sa_column=Column(String(500), nullable=True),
    )
    checked_at: datetime = Field(
        default_factory=utc_now,
        sa_column=Column(
            DateTime(timezone=True),
            nullable=False,
            default=utc_now,
            index=True,
        ),
    )

    service: Optional[MonitoredService] = Relationship(back_populates="check_results")
