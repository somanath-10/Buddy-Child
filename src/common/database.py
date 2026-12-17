from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class DatabaseSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="BUDDY_DB_", hide_input_in_errors=True)

    host: str = Field(default="127.0.0.1", min_length=1)
    port: int = Field(default=5432, ge=1, le=65535)
    name: str = Field(default="buddy_dev", min_length=1)
    user: str = Field(default="buddy_gateway", min_length=1)
    password: SecretStr | None = None

    def url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            host=self.host,
            port=self.port,
            database=self.name,
            username=self.user,
            password=self.password.get_secret_value() if self.password else None,
        )
