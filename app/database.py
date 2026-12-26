"""Database engine, session management, and schema initialization."""

from collections.abc import Generator
from typing import Optional

from sqlalchemy import Engine, text
from sqlmodel import Session, SQLModel, create_engine

from app.config import get_settings

_engine: Optional[Engine] = None


def get_engine() -> Engine:
    """Create the SQLAlchemy engine lazily so importing modules needs no live DB."""
    global _engine
    if _engine is None:
        settings = get_settings()
        database_url = settings.resolved_database_url
        connect_args = (
            {"check_same_thread": False} if database_url.startswith("sqlite") else {}
        )
        _engine = create_engine(
            database_url,
            echo=False,
            pool_pre_ping=True,
            connect_args=connect_args,
        )
    return _engine


def init_db() -> None:
    """Create database tables if they do not already exist."""
    # Import models here so SQLModel registers all table metadata before create_all().
    import app.models  # noqa: F401

    SQLModel.metadata.create_all(get_engine())


def get_session() -> Generator[Session, None, None]:
    """FastAPI dependency that yields a scoped SQLModel database session."""
    with Session(get_engine()) as session:
        yield session


def check_database_connection() -> bool:
    """Return True if a lightweight query succeeds against the database."""
    try:
        with Session(get_engine()) as session:
            session.exec(text("SELECT 1"))
        return True
    except Exception:
        return False


def dispose_engine() -> None:
    """Dispose the database connection pool cleanly on shutdown."""
    global _engine
    if _engine is not None:
        _engine.dispose()
        _engine = None
