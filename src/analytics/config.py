from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="ANALYTICS_")

    database_url: str = "sqlite:///./analytics.db"
    echo_sql: bool = False

    redis_url: str = "redis://localhost:6379/0"
    # Must match SALES_OUTBOX_STREAM_PREFIX in Sales so we read the same stream.
    outbox_stream_prefix: str = "sales"
    consumer_group: str = "analytics"
    consumer_name: str = "analytics-1"
    block_ms: int = 1000
    batch_size: int = 32

    api_host: str = "0.0.0.0"  # noqa: S104  bind-all in container
    api_port: int = 8006


@lru_cache
def get_settings() -> Settings:
    return Settings()
