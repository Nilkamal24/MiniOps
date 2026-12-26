"""Pydantic/SQLModel request and response schemas for the API."""

from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.security import validate_service_url


def _clean_name(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError("Service name must not be empty.")
    return cleaned


class ServiceCreate(BaseModel):
    """Request body for registering a new monitored service."""

    name: str = Field(min_length=1, max_length=120, examples=["Example Homepage"])
    url: str = Field(min_length=1, max_length=2048, examples=["https://example.com"])
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        return _clean_name(value)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: str) -> str:
        return validate_service_url(value, resolve_dns=True)


class ServiceUpdate(BaseModel):
    """Request body for partially updating an existing monitored service."""

    name: Optional[str] = Field(default=None, max_length=120)
    url: Optional[str] = Field(default=None, max_length=2048)
    enabled: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return _clean_name(value)

    @field_validator("url")
    @classmethod
    def validate_url(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return validate_service_url(value, resolve_dns=True)


class ServiceRead(BaseModel):
    """Response schema representing a monitored service."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    url: str
    enabled: bool
    created_at: datetime


class CheckResultRead(BaseModel):
    """Response schema representing a single historical health check."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    service_id: int
    is_up: bool
    status_code: Optional[int]
    response_time_ms: Optional[float]
    error_message: Optional[str]
    checked_at: datetime
