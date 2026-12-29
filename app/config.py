from pydantic import Field
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Values come from environment variables of the same name."""

    database_url: str = "sqlite:///./pulsecheck.db"
    request_timeout: float = 10.0
    max_concurrency: int = 20
    retention_days: int = 30
    # Slack-compatible incoming webhook. Empty disables alerts.
    webhook_url: str = ""
    # Failed checks in a row before a site is reported as down.
    failure_threshold: int = Field(default=2, ge=1)
    # Password for the dashboard and API. Empty disables the login.
    app_password: str = ""


settings = Settings()
