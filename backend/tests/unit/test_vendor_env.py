"""The vendor SDKs' variables reach the process environment from backend/.env."""

from __future__ import annotations

import os

import pytest

from reachloop.config import VENDOR_ENV, export_vendor_env


@pytest.fixture
def clean_env(monkeypatch):
    for name in (*VENDOR_ENV, "REACHLOOP_SARVAM_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def test_vendor_variables_are_copied_from_the_env_file(tmp_path, clean_env, monkeypatch):
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LIVEKIT_URL=wss://example.livekit.cloud\nLIVEKIT_API_KEY=key\nLIVEKIT_API_SECRET=\n"
        "REACHLOOP_SARVAM_API_KEY=sk_test\nREACHLOOP_MASTER_KEY=not-a-vendor-variable\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("LIVEKIT_API_KEY", "from-the-shell")
    export_vendor_env(env_file)
    assert os.environ["LIVEKIT_URL"] == "wss://example.livekit.cloud"
    assert os.environ["LIVEKIT_API_KEY"] == "from-the-shell"  # the real environment wins
    assert "LIVEKIT_API_SECRET" not in os.environ  # empty values are not exported
    assert os.environ["SARVAM_API_KEY"] == "sk_test"
    assert os.environ.get("REACHLOOP_MASTER_KEY") != "not-a-vendor-variable"


def test_a_missing_env_file_changes_nothing(tmp_path, clean_env):
    export_vendor_env(tmp_path / "absent.env")
    assert not any(os.environ.get(name) for name in VENDOR_ENV)
