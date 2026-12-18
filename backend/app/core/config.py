import re
from functools import lru_cache

from pydantic import Field, SecretStr, ValidationInfo, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    app_password: str
    secret_key: str
    encryption_key: str
    database_url: str = "sqlite+aiosqlite:////data/app.db"
    # Legacy settings retained for compatibility; the supervisor uses the global database setting.
    sync_default_interval_seconds: int = 60
    sync_min_interval_seconds: int = 30
    max_concurrent_syncs: int = 5
    mcp_enabled: bool = False
    mcp_token: SecretStr = Field(default=SecretStr(""), validate_default=True)
    mcp_allow_send: bool = False
    mcp_allowed_hosts: str = "localhost,localhost:*,127.0.0.1,127.0.0.1:*"
    mcp_allowed_origins: str = ""

    @field_validator("mcp_token")
    @classmethod
    def validate_mcp_token(cls, token: SecretStr, info: ValidationInfo) -> SecretStr:
        if info.data.get("mcp_enabled") and not re.fullmatch(
            r"(?=.{32,}$)[A-Za-z0-9._~+/-]+=*", token.get_secret_value()
        ):
            raise ValueError("MCP_TOKEN must contain at least 32 bearer-token characters")
        return token


@lru_cache
def get_settings() -> Settings:
    return Settings()
