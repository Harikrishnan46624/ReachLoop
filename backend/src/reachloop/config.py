"""Runtime settings, read from REACHLOOP_* environment variables or a .env file (see ENV_FILES)."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Settings files, later ones overriding earlier ones: the repository root, backend/, then the
# folder the process starts in. Files that do not exist are skipped.
_BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILES: tuple[Path, ...] = (_BACKEND_DIR.parent / ".env", _BACKEND_DIR / ".env", Path(".env"))

# Variables the LiveKit and Sarvam SDKs read from the process environment themselves.
VENDOR_ENV = (
    "LIVEKIT_URL",
    "LIVEKIT_API_KEY",
    "LIVEKIT_API_SECRET",
    "SARVAM_API_KEY",
    "REACHLOOP_AGENT_NAME",
)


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
    # An empty value (NAME=) means "not set": an empty webhook secret must never count as a secret.
    model_config = SettingsConfigDict(
        env_prefix="REACHLOOP_",
        env_file=ENV_FILES,
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    env: Literal["dev", "test", "prod"] = "dev"

    # The API connects as reachloop_app, which row-level security confines to one workspace.
    database_url: str = "postgresql+asyncpg://reachloop_app:reachloop_app@localhost:5434/reachloop"
    # Migrations and admin commands (creating workspaces, issuing keys) use the schema owner.
    admin_database_url: str = "postgresql+asyncpg://reachloop:reachloop@localhost:5434/reachloop"

    phone_hash_key: SecretStr
    master_key: SecretStr

    object_dir: Path = Path("var/objects")
    max_upload_bytes: int = 20 * 1024 * 1024
    max_import_rows: int = 50_000
    default_phone_region: str = "IN"

    # Language models. Without a key the analyser has no provider: each connected call is retried
    # a few times, then waits in the human review queue.
    sarvam_api_key: SecretStr | None = None
    analyser_prompt_version: str = "1.0.0"

    fact_sheet_prompt_version: str = "1.0.0"
    agent_prompt_version: str = "1.0.0"

    # Embeddings for knowledge search. "hashing" is a development stand-in that the app refuses in
    # production; "openai_compatible" calls {embedding_base_url}/embeddings, for example a BGE-M3
    # server. An optional reranker with a /rerank endpoint orders the fused candidates.
    embedding_provider: Literal["hashing", "openai_compatible"] = "hashing"
    embedding_base_url: str | None = None
    embedding_model: str = "bge-m3"
    embedding_api_key: SecretStr | None = None
    reranker_url: str | None = None

    # The journey worker (python -m reachloop.worker).
    worker_poll_seconds: float = 2.0
    worker_batch_size: int = 20
    worker_concurrency: int = 5

    # The dialler (python -m reachloop.dialler). LiveKit credentials come from LIVEKIT_URL,
    # LIVEKIT_API_KEY and LIVEKIT_API_SECRET; without them the dialler records dispatches only.
    dialler_poll_seconds: float = 2.0
    dial_starts_per_tick: int = 5  # Sarvam rejects WebSocket bursts, so new calls ramp up
    platform_max_concurrent_calls: int = 300
    agent_name: str = "reachloop-outbound"
    # Where the agent reaches this API, and the secret its per-call tokens are signed with.
    public_api_url: str = "http://127.0.0.1:8000"
    agent_token_key: SecretStr | None = None
    livekit_sip_trunk_ids: str = ""  # comma-separated outbound trunk ids, primary first
    min_credit_balance_inr: str = "50"

    # WhatsApp Cloud API, reached directly or through a Business Solution Provider that exposes it.
    whatsapp_mode: Literal["recording", "cloud_api"] = "recording"
    whatsapp_graph_url: str = "https://graph.facebook.com"
    whatsapp_graph_version: str = "v23.0"
    whatsapp_app_secret: SecretStr | None = None  # signs webhooks
    whatsapp_verify_token: SecretStr | None = None  # answers the webhook subscription check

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

    @property
    def agent_token_key_bytes(self) -> bytes:
        """The agent-token signing key; derived from the master key when not set separately."""
        if self.agent_token_key is not None:
            return _decode_key(self.agent_token_key.get_secret_value())
        return hmac.new(self.master_key_bytes, b"reachloop agent tokens v1", hashlib.sha256).digest()

    @property
    def sip_trunk_ids(self) -> list[str]:
        return [t.strip() for t in self.livekit_sip_trunk_ids.split(",") if t.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # keys come from the environment


def export_vendor_env(env_file: str | Path | None = None) -> None:
    """Put the vendor SDKs' variables into the process environment, for the dialler and agent worker.

    Settings reads the .env files itself, but the LiveKit and Sarvam SDKs read only the process
    environment. This copies their variables from the same file without overriding anything already
    set, and lets REACHLOOP_SARVAM_API_KEY stand in for the SDK's SARVAM_API_KEY.
    """
    values: dict[str, str] = {}
    for path in ENV_FILES if env_file is None else (Path(env_file),):
        if path.is_file():
            values.update({k: v for k, v in dotenv_values(path).items() if v})
    for name in VENDOR_ENV:
        if not os.environ.get(name) and values.get(name):
            os.environ[name] = values[name]
    if not os.environ.get("SARVAM_API_KEY"):
        key = os.environ.get("REACHLOOP_SARVAM_API_KEY") or values.get("REACHLOOP_SARVAM_API_KEY")
        if key:
            os.environ["SARVAM_API_KEY"] = key
