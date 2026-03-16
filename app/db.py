from collections.abc import Generator

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session, declarative_base, sessionmaker

from app.config import get_settings


settings = get_settings()
engine = create_engine(settings.database_url, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
Base = declarative_base()


def ensure_ingestion_run_schema() -> None:
    inspector = inspect(engine)
    if "ingestion_runs" not in inspector.get_table_names():
        return

    columns = {column["name"] for column in inspector.get_columns("ingestion_runs")}
    ddl_statements: list[str] = []

    if engine.dialect.name == "postgresql":
        ddl_statements.append("ALTER TABLE ingestion_runs ALTER COLUMN notes TYPE TEXT")

    additions = {
        "last_error": "TEXT",
        "total_venues": "INTEGER DEFAULT 0",
        "processed_venues": "INTEGER DEFAULT 0",
        "succeeded_venues": "INTEGER DEFAULT 0",
        "skipped_venues": "INTEGER DEFAULT 0",
        "rankings_count": "INTEGER DEFAULT 0",
        "current_venue_ref": "INTEGER",
        "current_venue_name": "VARCHAR(255)",
    }
    for column_name, column_type in additions.items():
        if column_name not in columns:
            ddl_statements.append(
                f"ALTER TABLE ingestion_runs ADD COLUMN {column_name} {column_type}"
            )

    venue_columns = set()
    if "venues" in inspector.get_table_names():
        venue_columns = {column["name"] for column in inspector.get_columns("venues")}
        venue_additions = {
            "last_refresh_at": "TIMESTAMP WITH TIME ZONE" if engine.dialect.name == "postgresql" else "DATETIME",
            "last_refresh_status": "VARCHAR(32)",
        }
        for column_name, column_type in venue_additions.items():
            if column_name not in venue_columns:
                ddl_statements.append(
                    f"ALTER TABLE venues ADD COLUMN {column_name} {column_type}"
                )

    if ddl_statements:
        with engine.begin() as connection:
            for statement in ddl_statements:
                connection.execute(text(statement))


def init_db() -> None:
    import app.models  # noqa: F401

    Base.metadata.create_all(bind=engine)
    ensure_ingestion_run_schema()
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            connection.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))


def get_session() -> Generator[Session, None, None]:
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
