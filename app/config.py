from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Values come from environment variables of the same name."""

    database_url: str = "sqlite:///./pulsecheck.db"
    request_timeout: float = 10.0
    max_concurrency: int = 20
    retention_days: int = 30
    # Slack-compatible incoming webhook. Empty disables alerts.
    webhook_url: str = ""


settings = Settings()
