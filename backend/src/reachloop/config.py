"""Runtime settings, read from REACHLOOP_* environment variables or a .env file (see ENV_FILES)."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Settings files, later ones overriding earlier ones: the repository root, backend/, then the
# folder the process starts in. Files that do not exist are skipped.
_BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILES: tuple[Path, ...] = (_BACKEND_DIR.parent / ".env", _BACKEND_DIR / ".env", Path(".env"))

# An id Sarvam gives an org, workspace, app or telephony connection. Ids go into request paths,
# so nothing that could change the path (a slash, "..") is accepted.
SARVAM_ID = r"^[A-Za-z0-9][A-Za-z0-9_\-:]{0,99}$"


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
        # A field with an alias (the Langfuse keys) can still be set by name, as tests do.
        validate_by_name=True,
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
    # Any request body, refused with 413 before it is read when Content-Length says so. Leaves room
    # above max_upload_bytes for the multipart framing around an upload.
    max_request_bytes: int = Field(default=21 * 1024 * 1024, gt=0)
    # Requests per minute for each API key, agent token or, unauthenticated, client address, with
    # bursts up to rate_limit_burst. Counted per API process: put the gateway's own limit in
    # front in production. Webhooks and health checks are not limited. 0 turns it off.
    rate_limit_per_minute: int = Field(default=600, ge=0)
    rate_limit_burst: int = Field(default=60, gt=0)
    max_import_rows: int = 50_000
    default_phone_region: str = "IN"

    # Logs (reachloop.observability.logs). Each process writes JSON Lines to <log_dir>/<process>.jsonl,
    # rolled over at midnight UTC, keeping log_retention_days older files. The console shows text,
    # or JSON for a log platform that collects stdout. `reachloop logs` searches the files.
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["text", "json"] = "text"
    log_to_file: bool = True
    log_dir: Path = Path("var/logs")
    log_retention_days: int = Field(default=30, ge=1, le=400)
    # The same lines in the database table app_logs (migration 0016), written in the background
    # through the process's own database URL. Daily partitions older than log_db_retention_days are
    # dropped by the worker. `reachloop logs` reads the table when this is on.
    log_to_db: bool = True
    log_db_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_db_retention_days: int = Field(default=30, ge=1, le=400)
    # An API request slower than this is logged as a warning, to find what made the console slow.
    log_slow_request_ms: int = Field(default=2_000, ge=1)

    # Traces of the language-model work in Langfuse (reachloop.observability.tracing). On only when
    # langfuse_enabled is true and the base URL and both keys are set; a platform admin can then
    # still switch it off and on again from the console (Platform > Controls & health). The keys
    # may also be given under Langfuse's own names (LANGFUSE_PUBLIC_KEY, ...); REACHLOOP_ wins.
    langfuse_enabled: bool = True
    langfuse_base_url: str | None = Field(
        default=None, validation_alias=AliasChoices("REACHLOOP_LANGFUSE_BASE_URL", "LANGFUSE_BASE_URL")
    )
    langfuse_public_key: str | None = Field(
        default=None, validation_alias=AliasChoices("REACHLOOP_LANGFUSE_PUBLIC_KEY", "LANGFUSE_PUBLIC_KEY")
    )
    langfuse_secret_key: SecretStr | None = Field(
        default=None, validation_alias=AliasChoices("REACHLOOP_LANGFUSE_SECRET_KEY", "LANGFUSE_SECRET_KEY")
    )
    # Off: traces carry ids, models, tokens, cost, latency and status only. On: also prompts,
    # replies, transcripts and search queries (phone numbers and emails still masked). Turn it on
    # only where Langfuse is cleared to hold what people said.
    langfuse_capture_content: bool = False
    langfuse_sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)
    # Langfuse shows cost in US dollars; usage rows keep the exact rupee figure. Approximate.
    langfuse_inr_per_usd: Decimal = Field(default=Decimal("88"), gt=0)

    # Language models. Without a key the analyser has no provider: each connected call is retried
    # a few times, then waits in the human review queue.
    sarvam_api_key: SecretStr | None = None
    # 1.1.0 is 1.0.0 with the same rules, laid out more clearly. 1.2.0 builds on 1.1.0 with a
    # field guide from the campaign and the null, mapping and counsellor rules learnt from the first
    # live calls (16-18 December 2026), where 1.0.0 invented field values and labelled a parent who
    # asked for a counsellor "unclear".
    analyser_prompt_version: str = "1.2.0"

    fact_sheet_prompt_version: str = "1.0.0"
    # 1.1.0 carries on from the person's earlier WhatsApp chats and calls; 1.2.0 talks like a
    # person on the phone and answers plainly when asked whether it is an AI; 1.3.0 keeps calls
    # brief, since every minute is billed. 1.4.0 states each rule once (~13% fewer tokens); in the
    # live conversation evaluation of 16 December 2026 it passed the gate where 1.3.0 did not, with
    # no stock phrases (1.3.0: 2-7% of replies). 1.5.0 adds the rules the first live calls
    # (16-18 December 2026) showed were missing: re-introduce on "Hello?", one question at a time,
    # ask again when a reply does not fit, never call a failed booking booked. 1.6.0 rewords the
    # identity line only; the AI disclosure and the plain answer when asked stay.
    agent_prompt_version: str = "1.6.0"
    # The agent that answers a call someone makes to an inbound line (services/inbound_calls.py).
    # 1.2.0 is as brief as voice_agent 1.3.0; 1.3.0 is its candidate rewrite, as voice_agent 1.4.0.
    # No evaluation covers inbound calls yet, so the candidate stays unused.
    agent_inbound_prompt_version: str = "1.2.0"
    # 1.2.0 is 1.0.0 with shorter replies and a compact memory. 1.1.0 (more natural replies) scored
    # lower than 1.0.0 on the live evaluation and is not used. On 16 December 2026 neither 1.2.0
    # (pass 0.63-0.89) nor 1.3.0 (0.74-0.79) passed the 0.85 gate. 1.4.0 (the call script as
    # background, the language rule first, the actions as an ordered decision) scored 1.0, 0.89 and
    # 0.89 at temperature 0.1, passing the gate in two of three runs; 1.2.0 scored 0.74 alongside it.
    # 1.5.0 adds memory rules (only what was said or done, no promise recorded as done) and says a
    # scheduled call comes from the AI assistant; on 18 December 2026 it scored 0.89 and 0.95
    # (1.4.0: 0.89 alongside it).
    assistant_prompt_version: str = "1.5.0"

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

    # The dialler (python -m reachloop.dialler). It places calls through Sarvam Voice Agents (the
    # sarvam_* settings below); without them it records dispatches only.
    dialler_poll_seconds: float = 2.0
    dial_starts_per_tick: int = 5  # Sarvam dials about 2 calls a second by default: ramp up
    platform_max_concurrent_calls: int = 300
    # Where Sarvam reaches this API: the agent's tools, and the result of every call. Sarvam
    # calls it from the internet, so in any real use this is a public HTTPS address. The secret
    # signs the per-call tokens those requests carry.
    public_api_url: str = "http://127.0.0.1:8000"
    agent_token_key: SecretStr | None = None
    min_credit_balance_inr: str = "50"
    # The platform's own calling number. A campaign that attaches no caller ID of its own calls
    # from it, over sarvam_connection_id; a workspace that registers caller IDs can attach those
    # instead. Its series (140 or 1600) comes from the number itself, and calls from it pass the
    # same dial checks as a workspace's: a number outside both series is blocked for every campaign.
    platform_caller_number: str | None = Field(default=None, pattern=r"^\+\d{8,15}$")
    platform_caller_declaration_ref: str | None = Field(default=None, max_length=200)
    # Lets the platform's number call for every campaign type whatever its series, for example an
    # ordinary landline. This is the operator's decision about their own number; the declaration
    # check still applies, and a workspace's own caller IDs keep the 140/1600 rule.
    platform_caller_any_series: bool = False
    # Development only: the team's own phones, comma-separated, that `reachloop test-call` may ring
    # from the platform's number while that number cannot pass the caller-ID dial checks yet (an
    # ordinary landline, no declaration). Refused in production; campaigns never use it.
    test_call_numbers: str | None = Field(default=None, max_length=500)

    # Sarvam Voice Agents (apps.sarvam.ai): the voice agent runs on Sarvam, which places each call
    # from the number on a telephony connection and posts the result to /v1/webhooks/sarvam/calls.
    # The org, workspace, app and connection ids are in the Sarvam dashboard. The API key is the
    # Voice Agents key (Settings > API Key there), not the speech API key above.
    sarvam_agents_url: str = "https://apps.sarvam.ai"
    sarvam_agents_api_key: SecretStr | None = None
    sarvam_org_id: str | None = Field(default=None, pattern=SARVAM_ID)
    sarvam_workspace_id: str | None = Field(default=None, pattern=SARVAM_ID)
    sarvam_app_id: str | None = Field(default=None, pattern=SARVAM_ID)
    sarvam_app_version: int | None = Field(default=None, ge=1)  # a committed version of the app
    sarvam_connection_id: str | None = Field(default=None, pattern=SARVAM_ID)  # the platform's number
    sarvam_call_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    # Incoming calls. Sarvam's inbound deployment calls the on-start API
    # (/v1/webhooks/sarvam/inbound/start) before the agent speaks, and it must send this key, in
    # the X-ReachLoop-Key header or as ?key=. Unset: the on-start API refuses every call.
    sarvam_inbound_key: SecretStr | None = None

    # WhatsApp Cloud API, reached directly or through a Business Solution Provider that exposes it.
    # This is the platform's number: every workspace sends from it and receives replies on it,
    # unless the workspace connects a WhatsApp Business number of its own (PUT /v1/whatsapp-account).
    # Use a system-user access token: the temporary token from the Meta app dashboard expires
    # after a day.
    whatsapp_mode: Literal["recording", "cloud_api"] = "recording"
    whatsapp_graph_url: str = "https://graph.facebook.com"
    whatsapp_graph_version: str = "v23.0"
    whatsapp_phone_number_id: str | None = Field(default=None, pattern=r"^\d{5,40}$")
    whatsapp_business_account_id: str | None = Field(default=None, pattern=r"^\d{5,40}$")  # template sync
    whatsapp_access_token: SecretStr | None = None
    whatsapp_display_number: str | None = Field(default=None, max_length=20)  # shown to workspaces
    whatsapp_app_secret: SecretStr | None = None  # signs webhooks
    whatsapp_verify_token: SecretStr | None = None  # answers the webhook subscription check
    # Meta lead ads (lead sources of kind meta_lead_ads): the Meta app whose "leadgen" webhook
    # posts to /v1/webhooks/meta-leads. Unset: the WhatsApp app's secret and verify token are used,
    # for a single Meta app that does both. Each source holds its own page access token.
    meta_leads_app_secret: SecretStr | None = None
    meta_leads_verify_token: SecretStr | None = None
    # Open the visit booking and course enquiry Flows in replies from the platform's number. Turn
    # on only after `reachloop whatsapp publish-flows` has published them on its business account.
    whatsapp_flows: bool = False
    # The WhatsApp assistant answers typed messages with the model (services/assistant.py) and
    # follows up after calls; taps, forms and STOP stay rule-based. Off: typed messages become
    # counsellor tasks, as before. Messages that arrive within the debounce get one answer.
    whatsapp_assistant: bool = True
    assistant_debounce_seconds: float = Field(4.0, ge=0, le=60)
    # Blue ticks: when we answer a person's message, tell WhatsApp we read it, with "typing..." while
    # the assistant writes. Off: their messages stay grey (delivered) however we answer.
    whatsapp_read_receipts: bool = True

    # The shared cache (reachloop/cache.py): Redis or Valkey, e.g. redis://:password@127.0.0.1:6380/0.
    # Unset, nothing is cached. It holds only material derived from approved knowledge sets, never
    # anything about a person, and it fails open: when Redis is slow or down, answers come from
    # PostgreSQL as before. Production needs TLS (rediss://) and a password.
    redis_url: SecretStr | None = None
    # Each read or write waits at most this long; the call path cannot afford more.
    redis_timeout_ms: int = Field(default=100, ge=5, le=2_000)
    redis_max_connections: int = Field(default=50, ge=1, le=1_000)
    # How long knowledge-search results live. Approved sets never change, so this only bounds how
    # long a deleted workspace's passages could stay (`reachloop cache purge` removes them at once).
    knowledge_cache_ttl_seconds: int = Field(default=86_400, ge=60, le=7 * 86_400)

    # --- The data-sharing API (/v1/data, data keys and webhooks) ---
    # The longest a data key may live; every data key has an expiry.
    data_key_max_days: int = Field(default=365, ge=1, le=730)
    # Active data keys and webhook endpoints one workspace may hold.
    max_data_keys: int = Field(default=25, ge=1, le=500)
    max_webhook_endpoints: int = Field(default=10, ge=1, le=100)
    # How long events stay readable from /v1/data/events and redeliverable to webhooks.
    data_event_retention_days: int = Field(default=30, ge=1, le=365)
    webhook_timeout_seconds: float = Field(default=10.0, gt=0, le=30)
    # Consecutive failed attempts after which an endpoint is disabled until someone re-enables it.
    webhook_disable_after_failures: int = Field(default=50, ge=1, le=1_000)
    # Development only: allow http:// and private-network webhook URLs (a receiver on localhost).
    # Refused in production, where every receiver must be public HTTPS.
    webhook_allow_private_urls: bool = False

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

    @model_validator(mode="after")
    def _check_whatsapp(self) -> Settings:
        token = self.whatsapp_access_token.get_secret_value().strip() if self.whatsapp_access_token else ""
        if self.whatsapp_mode == "cloud_api" and not (self.whatsapp_phone_number_id and token):
            raise ValueError(
                "REACHLOOP_WHATSAPP_MODE=cloud_api needs REACHLOOP_WHATSAPP_PHONE_NUMBER_ID and "
                "REACHLOOP_WHATSAPP_ACCESS_TOKEN"
            )
        return self

    @model_validator(mode="after")
    def _check_test_calls(self) -> Settings:
        if self.env == "prod" and self.test_call_numbers:
            raise ValueError("REACHLOOP_TEST_CALL_NUMBERS is for development only; unset it in production")
        return self

    @model_validator(mode="after")
    def _check_webhooks(self) -> Settings:
        if self.env == "prod" and self.webhook_allow_private_urls:
            raise ValueError(
                "REACHLOOP_WEBHOOK_ALLOW_PRIVATE_URLS is for development only; unset it in production"
            )
        return self

    @model_validator(mode="after")
    def _check_redis(self) -> Settings:
        if self.redis_url is None:
            return self
        url = urlsplit(self.redis_url.get_secret_value().strip())
        if url.scheme not in ("redis", "rediss") or not url.hostname:
            raise ValueError("REACHLOOP_REDIS_URL must look like redis://[:password@]host:port/db")
        if self.env == "prod" and (url.scheme != "rediss" or not url.password):
            raise ValueError("REACHLOOP_REDIS_URL needs TLS (rediss://) and a password in production")
        return self

    @property
    def phone_hash_key_bytes(self) -> bytes:
        return _decode_key(self.phone_hash_key.get_secret_value())

    @property
    def meta_leads_secret(self) -> SecretStr | None:
        """The secret that signs Meta lead webhooks: its own, else the WhatsApp app's."""
        return self.meta_leads_app_secret or self.whatsapp_app_secret

    @property
    def meta_leads_token(self) -> SecretStr | None:
        """The token that answers Meta's lead webhook check: its own, else the WhatsApp app's."""
        return self.meta_leads_verify_token or self.whatsapp_verify_token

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
    def sarvam_calling_configured(self) -> bool:
        """True when the dialler can ask Sarvam to place calls: key, app and a connection."""
        key = self.sarvam_agents_api_key.get_secret_value().strip() if self.sarvam_agents_api_key else ""
        return bool(
            key
            and self.sarvam_org_id
            and self.sarvam_workspace_id
            and self.sarvam_app_id
            and self.sarvam_app_version
            and self.sarvam_connection_id
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # keys come from the environment
