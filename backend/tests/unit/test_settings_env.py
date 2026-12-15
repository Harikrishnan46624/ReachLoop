"""Empty values in the environment or .env mean "not set"."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from reachloop.config import ENV_FILES, Settings
from reachloop.services.dial_facts import platform_number

BACKEND = Path(__file__).resolve().parents[2]


def test_empty_values_are_unset(monkeypatch):
    for name, value in {
        "REACHLOOP_WHATSAPP_APP_SECRET": "",
        "REACHLOOP_WHATSAPP_VERIFY_TOKEN": "",
        "REACHLOOP_AGENT_TOKEN_KEY": "",
        "REACHLOOP_SARVAM_API_KEY": "",
        "REACHLOOP_EMBEDDING_BASE_URL": "",
        "REACHLOOP_RERANKER_URL": "",
        "REACHLOOP_DIAL_STARTS_PER_TICK": "",
    }.items():
        monkeypatch.setenv(name, value)
    settings = Settings(_env_file=None)  # the environment only, not the developer's .env
    assert settings.whatsapp_app_secret is None
    assert settings.whatsapp_verify_token is None
    assert settings.agent_token_key is None
    assert settings.sarvam_api_key is None
    assert settings.embedding_base_url is None
    assert settings.reranker_url is None
    assert settings.dial_starts_per_tick == 5
    assert len(settings.agent_token_key_bytes) == 32


def test_live_whatsapp_needs_the_platform_number_and_token(monkeypatch):
    monkeypatch.setenv("REACHLOOP_WHATSAPP_MODE", "cloud_api")
    with pytest.raises(ValidationError, match="REACHLOOP_WHATSAPP_PHONE_NUMBER_ID"):
        Settings(_env_file=None)
    monkeypatch.setenv("REACHLOOP_WHATSAPP_PHONE_NUMBER_ID", "1065550001")
    monkeypatch.setenv("REACHLOOP_WHATSAPP_ACCESS_TOKEN", "   ")  # blank is not a token
    with pytest.raises(ValidationError, match="REACHLOOP_WHATSAPP_ACCESS_TOKEN"):
        Settings(_env_file=None)
    monkeypatch.setenv("REACHLOOP_WHATSAPP_ACCESS_TOKEN", "EAAG-test-token")
    settings = Settings(_env_file=None)
    assert settings.whatsapp_phone_number_id == "1065550001"
    assert "EAAG" not in repr(settings)  # the token never shows in logs
    monkeypatch.setenv("REACHLOOP_WHATSAPP_PHONE_NUMBER_ID", "not-a-number")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_settings_files_are_found_from_any_working_folder():
    names = [(path.parent.name, path.name) for path in ENV_FILES[:2]]
    assert names == [(BACKEND.parent.name, ".env"), ("backend", ".env")]


def test_the_platform_calling_number_is_optional_and_its_series_comes_from_the_number():
    base = Settings(_env_file=None, platform_caller_number=None)  # type: ignore[call-arg]
    assert platform_number(base) is None
    for number, series in (("+911401234567", "140"), ("+911600123456", "1600"), ("+14849649034", None)):
        found = platform_number(base.model_copy(update={"platform_caller_number": number}))
        assert found is not None and (found.series, found.declared, found.source) == (
            series,
            False,
            "platform",
        )
    declared = base.model_copy(
        update={"platform_caller_number": "+911401234567", "platform_caller_declaration_ref": "A2P-1"}
    )
    assert platform_number(declared).declared  # type: ignore[union-attr]
    with pytest.raises(ValidationError):
        Settings(_env_file=None, platform_caller_number="1401234567")  # type: ignore[call-arg]


def test_test_call_numbers_are_refused_in_production(monkeypatch):
    monkeypatch.setenv("REACHLOOP_TEST_CALL_NUMBERS", "+919810000099")
    assert Settings(_env_file=None).test_call_numbers == "+919810000099"
    monkeypatch.setenv("REACHLOOP_ENV", "prod")
    with pytest.raises(ValidationError, match="REACHLOOP_TEST_CALL_NUMBERS"):
        Settings(_env_file=None)
