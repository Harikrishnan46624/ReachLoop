"""Gate 2 tooling: the WhatsApp readiness check and the native-speaker review pack."""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path

import httpx
import pytest
from openpyxl import load_workbook

from reachloop.agent.behaviour import FAREWELL, INBOUND_OPENING
from reachloop.channels.library import message_library
from reachloop.channels.whatsapp import WhatsAppCredentials
from reachloop.channels.whatsapp_cloud import CloudApiWhatsAppSender, GraphError, ProviderTemplate
from reachloop.domain import replies
from reachloop.domain.languages import Language
from reachloop.services import language_review as lr
from reachloop.services import whatsapp_readiness as wr

WABA = "2000000001"
CREDENTIALS = WhatsAppCredentials("1065550001", "EAAG-test-token")

# --- WhatsApp readiness ----------------------------------------------------------------------

GOOD_TOKEN = {
    "is_valid": True,
    "application": "ReachLoop",
    "type": "SYSTEM_USER",
    "expires_at": 0,
    "scopes": ["whatsapp_business_messaging", "whatsapp_business_management", "business_management"],
    "granular_scopes": [
        {"scope": "whatsapp_business_messaging", "target_ids": [WABA]},
        {"scope": "whatsapp_business_management", "target_ids": [WABA]},
    ],
}
GOOD_NUMBER = {
    "display_phone_number": "+91 80 4000 0000",
    "verified_name": "ReachLoop",
    "name_status": "APPROVED",
    "code_verification_status": "VERIFIED",
    "quality_rating": "GREEN",
    "status": "CONNECTED",
}


def _approved_templates() -> list[ProviderTemplate]:
    return [
        ProviderTemplate(t.name, "en", "approved", t.category.value, f"id-{t.name}", [])
        for t in message_library().templates
    ]


def _facts(**changes) -> wr.AccountFacts:
    base = {
        "token": GOOD_TOKEN,
        "number": GOOD_NUMBER,
        "subscriptions": [{"whatsapp_business_api_data": {"name": "ReachLoop", "id": "1"}}],
        "templates": _approved_templates(),
        "flows": [{"name": f.name, "status": "PUBLISHED"} for f in message_library().flows],
    }
    return wr.AccountFacts(**{**base, **changes})


def _checks(facts: wr.AccountFacts, **changes) -> list[wr.Check]:
    options = {
        "waba_id": WABA,
        "display_number": "+918040000000",
        "app_secret": True,
        "verify_token": True,
        "flows_enabled": True,
    }
    return wr.readiness(facts, message_library(), **{**options, **changes})


def _failed(checks: list[wr.Check]) -> dict[str, str]:
    return {f"{c.area} {c.name}": c.detail for c in checks if c.level in (wr.Level.FAIL, wr.Level.WAIT)}


def test_a_fully_set_up_account_is_ready():
    checks = _checks(_facts())
    assert wr.ready(checks), _failed(checks)
    assert "READY: " in wr.report(checks)


@pytest.mark.parametrize(
    ("token", "failing"),
    [
        ({**GOOD_TOKEN, "type": "USER"}, "token system user"),
        ({**GOOD_TOKEN, "expires_at": 1_800_000_000}, "token expiry"),
        ({**GOOD_TOKEN, "scopes": ["whatsapp_business_messaging"]}, "token permissions"),
        (
            {
                **GOOD_TOKEN,
                "granular_scopes": [{"scope": "whatsapp_business_management", "target_ids": ["9"]}],
            },
            "token business account",
        ),
    ],
)
def test_a_token_that_is_not_a_permanent_system_user_token_fails(token, failing):
    checks = _checks(_facts(token=token))
    assert not wr.ready(checks)
    assert failing in _failed(checks)


def test_an_invalid_or_unreadable_token_fails_without_crashing():
    invalid = _checks(_facts(token={"is_valid": False, "error": {"message": "Session has expired"}}))
    assert _failed(invalid)["token valid"] == "Session has expired"
    unreadable = _checks(_facts(token=GraphError("Invalid OAuth access token (code 190)")))
    assert "code 190" in _failed(unreadable)["token readable"]


def test_templates_missing_pending_rejected_or_refiled_are_reported():
    templates = _approved_templates()
    first, second, third, fourth = (t.name for t in templates[:4])
    changed = [
        ProviderTemplate(second, "en", "pending", "utility", "2", []),
        ProviderTemplate(third, "en", "rejected", "utility", "3", [], rejected_reason="INVALID_FORMAT"),
        ProviderTemplate(fourth, "en", "approved", "marketing", "4", []),
        *[t for t in templates if t.name not in (first, second, third, fourth)],
    ]
    checks = {f"{c.area} {c.name}": c for c in _checks(_facts(templates=changed))}
    assert checks[f"template {first} (en)"].level is wr.Level.FAIL
    assert f"--only {first}" in checks[f"template {first} (en)"].detail
    assert checks[f"template {second} (en)"].level is wr.Level.WAIT
    assert "INVALID_FORMAT" in checks[f"template {third} (en)"].detail
    library_category = message_library().template(fourth).category.value
    if library_category != "marketing":
        assert checks[f"template {fourth} (en)"].level is wr.Level.WARN


def test_pending_review_keeps_the_account_not_ready():
    checks = _checks(_facts(number={**GOOD_NUMBER, "name_status": "PENDING_REVIEW"}))
    assert not wr.ready(checks)
    assert "number display name" in _failed(checks)


def test_flows_are_required_only_when_switched_on():
    unpublished = _facts(flows=[])
    assert not wr.ready(_checks(unpublished, flows_enabled=True))
    assert wr.ready(_checks(unpublished, flows_enabled=False))


def test_webhook_needs_a_subscription_and_both_secrets():
    checks = _failed(_checks(_facts(subscriptions=[]), app_secret=False))
    assert "webhook subscribed" in checks
    assert "webhook reachloop_whatsapp_app_secret" in checks


def test_a_display_number_that_is_not_the_real_one_fails():
    assert "number display number" in _failed(_checks(_facts(), display_number="+919999999999"))


async def test_gather_reads_every_part_and_reports_refusals():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        seen.append(path)
        if path.endswith("/debug_token"):
            assert request.url.params["input_token"] == "EAAG-test-token"
            return httpx.Response(200, json={"data": GOOD_TOKEN})
        if path.endswith("/1065550001"):
            return httpx.Response(200, json=GOOD_NUMBER)
        if path.endswith("/subscribed_apps"):
            return httpx.Response(200, json={"data": []})
        if path.endswith("/message_templates"):
            item = {
                "name": "visit_reminder",
                "language": "en",
                "status": "REJECTED",
                "category": "UTILITY",
                "rejected_reason": "TAG_CONTENT_MISMATCH",
                "components": [],
            }
            return httpx.Response(200, json={"data": [item]})
        return httpx.Response(400, json={"error": {"message": "Unsupported get request", "code": 100}})

    cloud = CloudApiWhatsAppSender(
        CREDENTIALS, client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
    )
    facts = await wr.gather(cloud, WABA)
    assert facts.token["type"] == "SYSTEM_USER" and facts.number["status"] == "CONNECTED"
    assert facts.subscriptions == []
    assert facts.templates[0].rejected_reason == "TAG_CONTENT_MISMATCH"
    assert isinstance(facts.flows, GraphError) and "code 100" in str(facts.flows)
    assert f"/v23.0/{WABA}/flows" in seen


# --- Language review pack ------------------------------------------------------------------

INDIC = re.compile("[ऀ-ॿഀ-ൿ]")


def test_the_pack_holds_every_text_the_gate_names():
    items = lr.collect_items()
    ids = [i.id for i in items]
    assert len(ids) == len(set(ids)), "ids must be unique"
    texts = {i.text for i in items}
    for language in lr.REVIEWED:
        assert f"opening.{language.value}" in ids and f"opening_no_name.{language.value}" in ids
        assert INBOUND_OPENING[language] in texts and FAREWELL[language] in texts
    assert {w for w in replies.STOP_PHRASES if INDIC.search(w)} <= texts
    assert {w for w in replies.GREETINGS if INDIC.search(w)} <= texts
    assert any(i.id.startswith("scenario.books_visit.hi-IN.") for i in items)
    assert "analyser.hinglish-warm-discuss.expected" in ids  # code-mixed calls in Latin script count
    assert "assistant.ml_roman_brochure.message1" in ids
    assert {v.id for v in lr.collect_voices()} == {"voice.asha_hi", "voice.asha_ml"}


def test_every_scripted_text_in_the_scenarios_is_in_the_pack():
    import yaml

    texts = {i.text for i in lr.collect_items()}
    scenarios = yaml.safe_load(
        (lr.EVALS_DIR / "conversations" / "scenarios.yaml").read_text(encoding="utf-8")
    )
    for scenario in scenarios:
        for language in lr.REVIEWED:
            assert set(scenario["caller"].get(language.value, [])) <= texts


def _fill(
    path: Path, verdicts: dict[str, tuple[str, str]], voice: str = "Natural", sign: bool = True
) -> None:
    """Answer every row OK, except the ids given (verdict, suggestion)."""
    book = load_workbook(path)
    for name in lr.SHEET.values():
        for row in book[name].iter_rows(min_row=2):
            verdict, suggestion = verdicts.get(row[0].value, ("OK", None))
            row[5].value, row[6].value = verdict, suggestion
    for row in book["Voices"].iter_rows(min_row=2):
        row[7].value = voice
    if sign:
        for row in book["Sign-off"].iter_rows(min_row=2):
            row[1].value, row[2].value = "Reviewer", "2026-12-20"
    book.save(path)


def _check(path: Path, items=None) -> list[lr.Findings]:
    answers, voices, signed = lr.read_workbook(path)
    return lr.check_answers(items or lr.collect_items(), lr.collect_voices(), answers, voices, signed)


def test_a_fully_approved_and_signed_pack_is_done(tmp_path):
    path = tmp_path / "review.xlsx"
    lr.write_workbook(lr.collect_items(), lr.collect_voices(), path)
    _fill(path, {})
    findings = _check(path)
    assert all(f.done for f in findings), lr.report(findings)


def test_an_unsigned_pack_is_not_done(tmp_path):
    path = tmp_path / "review.xlsx"
    lr.write_workbook(lr.collect_items(), lr.collect_voices(), path)
    _fill(path, {}, sign=False)
    assert not any(f.done for f in _check(path))


def test_a_requested_change_is_open_until_the_code_says_it(tmp_path):
    items = lr.collect_items()
    path = tmp_path / "review.xlsx"
    lr.write_workbook(items, lr.collect_voices(), path)
    better = "आपके समय के लिए शुक्रिया। हमारे काउंसलर आपसे बात करेंगे। नमस्ते।"
    _fill(path, {"farewell.hi-IN": ("Change", better)})
    hindi = _check(path, items)[0]
    assert len(hindi.to_apply) == 1 and better in hindi.to_apply[0]

    applied = [lr.Item(**{**i.__dict__, "text": better}) if i.id == "farewell.hi-IN" else i for i in items]
    assert _check(path, applied)[0].done


def test_text_changed_after_review_must_be_reviewed_again(tmp_path):
    items = lr.collect_items()
    path = tmp_path / "review.xlsx"
    lr.write_workbook(items, lr.collect_voices(), path)
    _fill(path, {})
    moved = [lr.Item(**{**i.__dict__, "text": i.text + "!"}) if i.id == "opening.ml-IN" else i for i in items]
    malayalam = _check(path, moved)[1]
    assert not malayalam.done and len(malayalam.stale) == 1


def test_missing_words_are_open_until_added(tmp_path):
    items = lr.collect_items()
    path = tmp_path / "review.xlsx"
    lr.write_workbook(items, lr.collect_voices(), path)
    _fill(path, {"add.stop_word.hi-IN": ("Change", "मत भेजो\nबंद")})
    hindi = _check(path, items)[0]
    assert hindi.to_apply == ["add.stop_word.hi-IN (backend/src/reachloop/domain/replies.py): add मत भेजो, बंद"]
    added = [
        *items,
        *(
            lr.Item(f"stop_word.{w}", Language.HINDI, "", "", "", w, "", group="stop_word")
            for w in ("मत भेजो", "बंद")
        ),
    ]
    assert _check(path, added)[0].done is False  # the two new words are not in the pack yet
    assert not _check(path, added)[0].to_apply


def test_a_voice_heard_as_not_acceptable_must_change(tmp_path):
    path = tmp_path / "review.xlsx"
    lr.write_workbook(lr.collect_items(), lr.collect_voices(), path)
    _fill(path, {}, voice="Not acceptable")
    assert all(any("voice not acceptable" in row for row in f.to_apply) for f in _check(path))


async def test_voice_samples_are_requested_at_phone_quality(tmp_path):
    requests = []
    wav = b"RIFF....WAVEfmt "

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        requests.append(body)
        assert request.headers["api-subscription-key"] == "sk-test"
        if body["target_language_code"] == "ml-IN" and "farewell" not in body["text"] and len(requests) % 2:
            return httpx.Response(402, text="credit exhausted")
        return httpx.Response(200, json={"audios": [base64.b64encode(wav).decode()]})

    items, voices = lr.collect_items(), lr.collect_voices()
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    samples = await lr.write_voice_samples(voices, items, tmp_path, "sk-test", client=client)
    assert all(r["speech_sample_rate"] == 8000 for r in requests)
    assert not any("{" in r["text"] for r in requests), "placeholders are filled in"
    assert len(requests) == 10  # five lines for each voice
    written = samples.files["voice.asha_hi"]
    assert len(written) == 5 and (tmp_path / written[0]).read_bytes() == wav
    assert samples.problems and all("HTTP 402" in p for p in samples.problems)


def test_meta_test_numbers_are_not_ready_for_real_follow_ups():
    test_number = {**GOOD_NUMBER, "display_phone_number": "+1 555-151-5168", "verified_name": "Test Number"}
    checks = _failed(_checks(_facts(number=test_number), display_number="+15551515168"))
    assert "number real number" in checks
