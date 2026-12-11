"""Short-lived tokens that let one agent job act on one call attempt and nothing else.

The dialler issues a token when it dispatches a call and puts it in the dispatch metadata. The
agent presents it on every request to the agent API, which checks the signature, the expiry
and that the attempt in the path is the attempt in the token. A token never grants access to
another attempt or another workspace.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

PREFIX = "agt"


class InvalidAgentToken(Exception):
    pass


@dataclass(frozen=True)
class AgentClaims:
    workspace_id: uuid.UUID
    attempt_id: uuid.UUID
    expires_at: datetime


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(key: bytes, body: str) -> str:
    return _b64(hmac.new(key, f"{PREFIX}.{body}".encode(), hashlib.sha256).digest())


def issue_agent_token(
    key: bytes, *, workspace_id: uuid.UUID, attempt_id: uuid.UUID, expires_at: datetime
) -> str:
    payload = {"w": str(workspace_id), "a": str(attempt_id), "e": int(expires_at.timestamp())}
    body = _b64(json.dumps(payload, separators=(",", ":")).encode())
    return f"{PREFIX}.{body}.{_sign(key, body)}"


def verify_agent_token(key: bytes, token: str, *, now: datetime) -> AgentClaims:
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != PREFIX or len(token) > 400:
        raise InvalidAgentToken("malformed")
    _, body, signature = parts
    # As bytes: comparing strings raises on non-ASCII, which anyone can put in a token.
    if not hmac.compare_digest(signature.encode(), _sign(key, body).encode()):
        raise InvalidAgentToken("bad signature")
    try:
        payload = json.loads(_unb64(body))
        claims = AgentClaims(
            workspace_id=uuid.UUID(payload["w"]),
            attempt_id=uuid.UUID(payload["a"]),
            expires_at=datetime.fromtimestamp(int(payload["e"]), UTC),
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise InvalidAgentToken("malformed") from exc
    if now >= claims.expires_at:
        raise InvalidAgentToken("expired")
    return claims
