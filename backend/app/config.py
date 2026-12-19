from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str = "postgresql+psycopg://cashflow:cashflow_local_pw@localhost:5432/cashflow"
    mf_collector_url: str = "http://mf-collector:8001"
    simplefin_access_url: str = ""
    app_password: str = ""
    session_max_age_days: int = 30

    enable_scheduler: bool = True
    sync_timezone: str = "Asia/Tokyo"
    us_local_timezone: str = "America/Los_Angeles"
    jp_local_timezone: str = "Asia/Tokyo"
    statements_dir: str = "/data/statements"

    # HTTP timeouts
    simplefin_timeout_seconds: float = 60.0
    mf_collector_timeout_seconds: float = 180.0
    fx_timeout_seconds: float = 20.0


settings = Settings()
