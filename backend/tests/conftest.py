"""Shared test setup. Keys here are throwaway values for tests only."""

from __future__ import annotations

import base64
import os

os.environ.setdefault("REACHLOOP_ENV", "test")
os.environ.setdefault("REACHLOOP_PHONE_HASH_KEY", base64.b64encode(b"h" * 32).decode())
os.environ.setdefault("REACHLOOP_MASTER_KEY", base64.b64encode(b"m" * 32).decode())
