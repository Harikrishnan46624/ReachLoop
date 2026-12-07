"""Runtime settings, read from REACHLOOP_* environment variables or backend/.env."""

from __future__ import annotations

import base64
import binascii
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _decode_key(value: str, *, exact: int | None = None, minimum: int = 32) -> bytes:
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("must be base64") from exc
    if exact is not None and len(raw) != exact:
        raise ValueError(f"must decode to exactly {exact} bytes")
    if len(raw) < minimum:
        raise ValueError(f"must decode to at least {minimum} bytes")
    return raw


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="REACHLOOP_", env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )

    env: Literal["dev", "test", "prod"] = "dev"

    # The API connects as reachloop_app, which row-level security confines to one workspace.
    database_url: str = "postgresql+asyncpg://reachloop_app:reachloop_app@localhost:5433/reachloop"
    # Migrations and admin commands (creating workspaces, issuing keys) use the schema owner.
    admin_database_url: str = "postgresql+asyncpg://reachloop:reachloop@localhost:5433/reachloop"

    phone_hash_key: SecretStr
    master_key: SecretStr

    object_dir: Path = Path("var/objects")
    max_upload_bytes: int = 20 * 1024 * 1024
    max_import_rows: int = 50_000
    default_phone_region: str = "IN"

    @field_validator("phone_hash_key")
    @classmethod
    def _check_hash_key(cls, value: SecretStr) -> SecretStr:
        _decode_key(value.get_secret_value())
        return value

    @field_validator("master_key")
    @classmethod
    def _check_master_key(cls, value: SecretStr) -> SecretStr:
        _decode_key(value.get_secret_value(), exact=32)
        return value

    @property
    def phone_hash_key_bytes(self) -> bytes:
        return _decode_key(self.phone_hash_key.get_secret_value())

    @property
    def master_key_bytes(self) -> bytes:
        return _decode_key(self.master_key.get_secret_value(), exact=32)


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # keys come from the environment
