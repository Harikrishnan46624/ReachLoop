"""Field encryption with one data key per workspace, and keyed hashes for lookups.

Every workspace has its own 256-bit data key. The database stores it wrapped by a
key-encryption key: a local master key in development, a cloud KMS key in production,
both behind KeyWrapper. Destroying a workspace's wrapped key makes everything
encrypted under it unreadable, which is how archives are erased.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from typing import Protocol
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_FORMAT_V1 = b"\x01"
_NONCE_BYTES = 12


class KeyWrapper(Protocol):
    key_id: str

    def wrap(self, data_key: bytes, workspace_id: UUID) -> bytes: ...

    def unwrap(self, wrapped: bytes, workspace_id: UUID) -> bytes: ...


class LocalKeyWrapper:
    """Wraps data keys with a master key held in configuration. Development only."""

    def __init__(self, master_key: bytes, key_id: str = "local-v1") -> None:
        if len(master_key) != 32:
            raise ValueError("master key must be 32 bytes")
        self._aead = AESGCM(master_key)
        self.key_id = key_id

    def wrap(self, data_key: bytes, workspace_id: UUID) -> bytes:
        nonce = os.urandom(_NONCE_BYTES)
        return _FORMAT_V1 + nonce + self._aead.encrypt(nonce, data_key, workspace_id.bytes)

    def unwrap(self, wrapped: bytes, workspace_id: UUID) -> bytes:
        if not wrapped.startswith(_FORMAT_V1):
            raise ValueError("unknown wrapped-key format")
        nonce = wrapped[1 : 1 + _NONCE_BYTES]
        return self._aead.decrypt(nonce, wrapped[1 + _NONCE_BYTES :], workspace_id.bytes)


def new_data_key() -> bytes:
    return AESGCM.generate_key(bit_length=256)


class FieldCipher:
    """AES-256-GCM under one workspace's data key.

    The context string is authenticated with the ciphertext, so a value copied into
    another column or object fails to decrypt instead of being read in the wrong place.
    """

    def __init__(self, data_key: bytes) -> None:
        self._aead = AESGCM(data_key)

    def encrypt(self, plaintext: bytes, context: str) -> bytes:
        nonce = os.urandom(_NONCE_BYTES)
        return _FORMAT_V1 + nonce + self._aead.encrypt(nonce, plaintext, context.encode())

    def decrypt(self, blob: bytes, context: str) -> bytes:
        if not blob.startswith(_FORMAT_V1):
            raise ValueError("unknown ciphertext format")
        nonce = blob[1 : 1 + _NONCE_BYTES]
        return self._aead.decrypt(nonce, blob[1 + _NONCE_BYTES :], context.encode())

    def encrypt_text(self, plaintext: str, context: str) -> bytes:
        return self.encrypt(plaintext.encode("utf-8"), context)

    def decrypt_text(self, blob: bytes, context: str) -> str:
        return self.decrypt(blob, context).decode("utf-8")


def keyed_hash(value: str, key: bytes) -> bytes:
    """HMAC-SHA256, used to find a phone number without storing it in clear."""
    return hmac.new(key, value.encode("utf-8"), hashlib.sha256).digest()


API_KEY_PREFIX = "rl"
# Data keys read only the data API. Their own prefix lets people and secret scanners tell them
# from console keys at a glance, and lets each route family refuse the other kind before any lookup.
DATA_KEY_PREFIX = "rld"
# Platform keys run every workspace. Their own prefix keeps them out of the workspace routes
# before any lookup, and makes a leaked one easy to spot.
PLATFORM_KEY_PREFIX = "rlp"


def new_api_key(kind_prefix: str = API_KEY_PREFIX) -> tuple[str, str, bytes]:
    """Return (full key shown once, display prefix, stored hash)."""
    prefix = secrets.token_hex(4)
    full = f"{kind_prefix}_{prefix}_{secrets.token_urlsafe(32)}"
    return full, prefix, hash_api_key(full)


def hash_api_key(full_key: str) -> bytes:
    # The key carries 256 bits of randomness, so a plain hash is enough; no salt or stretching needed.
    return hashlib.sha256(full_key.encode("utf-8")).digest()
