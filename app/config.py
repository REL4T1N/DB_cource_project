"""Environment settings. Validation errors contain names, never secret values."""
from dataclasses import dataclass, field
import os
import re


class ConfigurationError(ValueError):
    pass


def schema_name(value):
    if (not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", value)
            or value.startswith("pg_") or value in {"public", "information_schema"}):
        raise ConfigurationError("DB_SCHEMA must name a dedicated lowercase application schema")
    return value


def positive_integer(value, name, maximum=None):
    if not re.fullmatch(r"[0-9]+", value):
        raise ConfigurationError(f"{name} must be a positive integer")
    number = int(value)
    if number < 1 or (maximum is not None and number > maximum):
        raise ConfigurationError(f"{name} is outside the allowed range")
    return number


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    database: str
    user: str
    password: str = field(repr=False)
    schema: str
    jwt_secret: str = field(repr=False)
    token_ttl_seconds: int = 3600

    @classmethod
    def from_env(cls):
        required = ("DB_HOST", "DB_NAME", "DB_USER", "DB_PASSWORD", "DB_SCHEMA", "JWT_SECRET")
        missing = [key for key in required if not os.environ.get(key, "").strip()]
        if missing:
            raise ConfigurationError("Missing required settings: " + ", ".join(missing))
        return cls(
            host=os.environ["DB_HOST"],
            port=positive_integer(os.environ.get("DB_PORT", "5432"), "DB_PORT", 65535),
            database=os.environ["DB_NAME"], user=os.environ["DB_USER"],
            password=os.environ["DB_PASSWORD"], schema=schema_name(os.environ["DB_SCHEMA"]),
            jwt_secret=os.environ["JWT_SECRET"],
            token_ttl_seconds=positive_integer(
                os.environ.get("TOKEN_TTL_SECONDS", "3600"), "TOKEN_TTL_SECONDS"),
        )

    def connection_kwargs(self):
        return {
            "host": self.host, "port": self.port, "dbname": self.database,
            "user": self.user, "password": self.password, "connect_timeout": 3,
            "options": (f"-c search_path=pg_catalog,{self.schema},pg_temp "
                        "-c timezone=Europe/Moscow -c statement_timeout=3000"),
        }
