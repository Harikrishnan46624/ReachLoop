"""The analyser evaluation: the labelled dataset, scoring, the release gate and the command line."""

from __future__ import annotations

import json
import os

import yaml

from reachloop import config
from reachloop.analysis.call_analyser import CallAnalyser
from reachloop.domain.campaigns.outcome_schema import validate_outcome
from reachloop.evals.call_analysis import (
    EVAL_DIR,
    EvalCase,
    Gate,
    _same,
    check_gate,
    evaluate,
    load_cases,
    main,
    oracle_analyser,
    oracle_answer,
    summarise,
)
from reachloop.llm.types import ProviderError
from reachloop.prompts import prompt_registry
from tests.factories import scripted_gateway

CASES = load_cases(EVAL_DIR / "dataset.jsonl")
GATE = Gate.model_validate(yaml.safe_load((EVAL_DIR / "gate.yaml").read_text(encoding="utf-8")))
PROMPT = prompt_registry().get("call_analyser", "1.0.0")


def scripted(*replies) -> CallAnalyser:
    gateway, _ = scripted_gateway(*replies)
    return CallAnalyser(gateway, PROMPT)


def test_dataset_covers_every_label_and_the_pilot_languages():
    assert len(CASES) >= 18
    assert {c.language for c in CASES} >= {"en-IN", "hi-IN", "ml-IN"}
    labels = {(c.expected.outcome, c.expected.sub_label) for c in CASES}
    spec = CASES[0].spec()
    for label in spec.outcome.labels:
        assert any(outcome == label.key for outcome, _ in labels), f"no case for {label.key}"
    assert {("lead", "hot"), ("lead", "warm")} <= labels


def test_every_expected_answer_fits_its_template():
    for case in CASES:
        spec = case.spec()
        assert set(case.expected.fields) <= set(spec.outcome.fields_schema["properties"]), case.id
        assert validate_outcome(oracle_answer(case), spec.outcome) == [], case.id


async def test_oracle_run_scores_perfectly_and_passes_the_gate():
    results = await evaluate(CASES, lambda case: oracle_analyser(case, "1.0.0"))
    summary = summarise(results)

    assert summary["cases"] == len(CASES)
    assert summary["label_accuracy"] == 1.0
    assert summary["field_exact_match"] == 1.0
    assert summary["schema_valid_rate"] == 1.0
    assert summary["failure_rate"] == 0.0
    assert summary["mistakes"] == []
    assert set(summary["label_accuracy_by_language"]) == {c.language for c in CASES}
    assert summary["input_tokens"] == 1000 * len(CASES)
    assert check_gate(summary, GATE, None) == []


async def test_wrong_labels_fail_the_gate_and_are_listed():
    def always_unclear(case: EvalCase) -> CallAnalyser:
        # Keeps the booked slot so the answer passes the evidence rules; only the label is wrong.
        return scripted({**oracle_answer(case), "outcome": "unclear", "sub_label": "none"})

    summary = summarise(await evaluate(CASES, always_unclear))
    unclear = sum(c.expected.outcome == "unclear" for c in CASES)

    assert summary["label_accuracy"] == round(unclear / len(CASES), 4)
    assert summary["schema_valid_rate"] == 1.0
    assert summary["unclear_share"] == 1.0
    assert len(summary["mistakes"]) == len(CASES) - unclear
    problems = check_gate(summary, GATE, None)
    assert len(problems) == 1 and problems[0].startswith("label accuracy")


async def test_a_model_that_never_answers_counts_as_failures():
    def broken(_case: EvalCase) -> CallAnalyser:
        return scripted(ProviderError("http_400", "bad request", retryable=False, status=400))

    summary = summarise(await evaluate(CASES[:3], broken))

    assert summary["failure_rate"] == 1.0
    assert summary["schema_valid_rate"] == 0.0
    assert summary["label_accuracy"] == 0.0
    assert [m["got"] for m in summary["mistakes"]] == ["failed"] * 3
    problems = check_gate(summary, GATE, None)
    assert any(p.startswith("failure rate") for p in problems)
    assert any(p.startswith("schema validity") for p in problems)


def test_gate_compares_against_the_baseline():
    baseline = {"label_accuracy": 0.97, "field_exact_match": 0.95}
    steady = {
        "label_accuracy": 0.965,
        "field_exact_match": 0.94,
        "schema_valid_rate": 1.0,
        "failure_rate": 0.0,
    }
    assert check_gate(steady, GATE, baseline) == []

    worse = {**steady, "label_accuracy": 0.95, "field_exact_match": 0.92}
    problems = check_gate(worse, GATE, baseline)
    assert len(problems) == 2
    assert problems[0].startswith("label accuracy fell 0.0200")
    assert problems[1].startswith("field match fell 0.0300")


def test_fields_match_by_instant_and_ignore_list_order():
    assert _same("2026-12-12T10:30:00+05:30", "2026-12-12T05:00:00+00:00")
    assert not _same("2026-12-12T10:30:00+05:30", "2026-12-12T11:00:00+05:30")
    assert _same(["fees", "transport"], ["transport", "fees"])
    assert not _same(["fees"], ["fees", "transport"])
    assert _same("Grade 6", " grade 6 ")
    assert _same(None, None) and not _same(None, "2026-12-12T10:30:00+05:30")


def test_command_line_oracle_run_writes_a_report_but_never_a_baseline(tmp_path, capsys):
    report, baseline = tmp_path / "report.json", tmp_path / "baseline.json"

    assert main(["--oracle", "--report", str(report), "--baseline", str(baseline)]) == 0
    written = json.loads(report.read_text(encoding="utf-8"))
    assert written["mode"] == "oracle" and written["gate"]["passed"] is True

    assert main(["--oracle", "--write-baseline", "--baseline", str(baseline)]) == 1
    assert not baseline.exists()
    assert "Not writing a baseline" in capsys.readouterr().err


def test_live_run_without_a_provider_key_stops_before_calling(monkeypatch, capsys):
    settings = config.Settings(
        env="test",
        phone_hash_key=os.environ["REACHLOOP_PHONE_HASH_KEY"],
        master_key=os.environ["REACHLOOP_MASTER_KEY"],
        sarvam_api_key=None,
    )
    monkeypatch.setattr(config, "get_settings", lambda: settings)

    assert main([]) == 2
    assert "REACHLOOP_SARVAM_API_KEY" in capsys.readouterr().err
