"""Shared test setup. Keys here are throwaway values for tests only."""

from __future__ import annotations

import base64
import os

from reachloop.config import Settings

# Tests never read a developer's .env: its keys would send test data to paid services, and its
# values would make results differ between machines. CI has no such file.
Settings.model_config["env_file"] = None

os.environ.setdefault("REACHLOOP_ENV", "test")
os.environ.setdefault("REACHLOOP_PHONE_HASH_KEY", base64.b64encode(b"h" * 32).decode())
os.environ.setdefault("REACHLOOP_MASTER_KEY", base64.b64encode(b"m" * 32).decode())
