"""Empty values in the environment or .env mean "not set"."""

from __future__ import annotations

from reachloop.config import Settings


def test_empty_values_are_unset(monkeypatch, tmp_path):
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
    monkeypatch.chdir(tmp_path)  # no .env here
    settings = Settings()
    assert settings.whatsapp_app_secret is None
    assert settings.whatsapp_verify_token is None
    assert settings.agent_token_key is None
    assert settings.sarvam_api_key is None
    assert settings.embedding_base_url is None
    assert settings.reranker_url is None
    assert settings.dial_starts_per_tick == 5
    assert len(settings.agent_token_key_bytes) == 32
