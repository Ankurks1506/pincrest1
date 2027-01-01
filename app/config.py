from pydantic_settings import BaseSettings, SettingsConfigDict


class AppConfig(BaseSettings):
    database_url: str = "sqlite:///./pinecrest.db"
    default_tenant: str = "pinecrest_health_alliance"
    data_dir: str = "./data"
    bearer_token: str = ""
    log_level: str = "INFO"
    enable_sms_export: bool = True

    model_config = SettingsConfigDict(env_prefix="PINECREST_")


config = AppConfig()
