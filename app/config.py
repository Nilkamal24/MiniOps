"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Optional
from urllib.parse import quote_plus

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central settings shared by the FastAPI service and the monitoring worker."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Optional explicit SQLAlchemy URL (useful for automated tests or custom setups).
    # Leave unset in Docker Compose so the URL is built safely from POSTGRES_* values.
    database_url: Optional[str] = None

    # PostgreSQL settings (no hardcoded credentials — values come from .env or environment).
    postgres_db: Optional[str] = None
    postgres_user: Optional[str] = None
    postgres_password: Optional[str] = None
    postgres_host: str = "db"
    postgres_port: int = Field(default=5432, ge=1, le=65535)

    # Worker settings.
    check_interval_seconds: int = Field(default=30, ge=5, le=3600)
    request_timeout_seconds: float = Field(default=5.0, gt=0.5, le=60.0)

    # Logging settings.
    log_level: str = "INFO"

    @property
    def resolved_database_url(self) -> str:
        """Return the SQLAlchemy database URL without embedding credentials in code."""
        if self.database_url and self.database_url.strip():
            return self.database_url.strip()

        missing = [
            name
            for name, value in (
                ("POSTGRES_DB", self.postgres_db),
                ("POSTGRES_USER", self.postgres_user),
                ("POSTGRES_PASSWORD", self.postgres_password),
            )
            if not value or not value.strip()
        ]
        if missing:
            raise ValueError(
                "Missing required database environment variables: "
                + ", ".join(missing)
                + ". Set DATABASE_URL or configure all POSTGRES_* variables in .env."
            )

        user = quote_plus(self.postgres_user.strip())
        password = quote_plus(self.postgres_password)
        db_name = quote_plus(self.postgres_db.strip())
        return (
            f"postgresql+psycopg://{user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{db_name}"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
