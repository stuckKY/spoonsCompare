from dataclasses import dataclass
from functools import lru_cache
import os


def env_flag(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    database_url: str = os.getenv(
        "DATABASE_URL", "sqlite+pysqlite:///./spoons_compare.db"
    )
    app_host: str = os.getenv("APP_HOST", "127.0.0.1")
    app_port: int = int(os.getenv("APP_PORT", "8000"))
    auto_refresh_enabled: bool = env_flag("AUTO_REFRESH_ENABLED", True)
    auto_refresh_delay_minutes: int = int(os.getenv("AUTO_REFRESH_DELAY_MINUTES", "5"))


@lru_cache
def get_settings() -> Settings:
    return Settings()
