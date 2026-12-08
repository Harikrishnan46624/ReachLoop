"""Regression evaluation of the call analyser against labelled transcripts.

    python -m reachloop.evals.call_analysis                      # live: needs REACHLOOP_SARVAM_API_KEY
    python -m reachloop.evals.call_analysis --oracle             # checks the dataset and harness only
    python -m reachloop.evals.call_analysis --write-baseline     # after a reviewed live run

Exit codes: 0 the gate passed, 1 it failed, 2 no model provider is configured.

Metrics: label accuracy (outcome and sub-label), outcome accuracy, exact match on each expected
field, JSON-schema validity, repair, review and failure rates, the Unclear share, latency and
cost. The gate in gate.yaml fails a run that falls below the absolute targets or drops further
than allowed from the stored baseline. Run it on every change to prompts, model ids or templates.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import uuid
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field

from reachloop.analysis.call_analyser import Analysis, CallAnalyser
from reachloop.domain.calls.transcript import ToolCall, Transcript, Turn
from reachloop.domain.campaigns.spec import NO_SUB_LABEL, CampaignSpec
from reachloop.domain.campaigns.templates import template_registry
from reachloop.domain.compliance.rules import IST
from reachloop.llm.gateway import ModelGateway
from reachloop.llm.providers import ScriptedProvider
from reachloop.llm.registry import model_registry
from reachloop.llm.types import Attribution, ProviderReply, TokenUsage
from reachloop.prompts import prompt_registry

EVAL_DIR = Path(__file__).resolve().parents[3] / "evals" / "call_analysis"
_CASE_NAMESPACE = uuid.UUID("5d0f3c8e-4c1a-4f3e-9a51-6b8e2f1d7c40")
_CALL_START = datetime(2026, 12, 8, 11, 0, tzinfo=IST)


class Expected(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: str
    sub_label: str = NO_SUB_LABEL
    # Only the fields listed are scored, each by exact match (date-times by instant).
    fields: dict[str, Any] = Field(default_factory=dict)


class EvalCase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9\-]{0,79}$")
    language: str
    tags: tuple[str, ...] = ()
    template: str = "admissions"
    template_version: str | None = None
    institution_name: str = "Greenfield Academy"
    contact: dict[str, Any]
    duration_seconds: int = Field(120, ge=1, le=900)
    opening_language: str = "en-IN"
    turns: tuple[Turn, ...]
    tool_calls: tuple[ToolCall, ...] = ()
    expected: Expected

    def spec(self) -> CampaignSpec:
        template = template_registry().get(self.template, self.template_version)
        data = template.spec.model_dump(mode="json")
        return CampaignSpec.model_validate({**data, "institution_name": self.institution_name})

    def transcript(self) -> Transcript:
        return Transcript(
            call_attempt_id=uuid.uuid5(_CASE_NAMESPACE, self.id),
            started_at=_CALL_START,
            ended_at=_CALL_START + timedelta(seconds=self.duration_seconds),
            opening_language=self.opening_language,
            end_reason="agent_end_call",
            turns=self.turns,
            tool_calls=self.tool_calls,
        )


def load_cases(path: Path) -> list[EvalCase]:
    cases = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                cases.append(EvalCase.model_validate_json(line))
            except ValueError as exc:
                raise ValueError(f"{path.name} line {number}: {exc}") from exc
    if len({c.id for c in cases}) != len(cases):
        raise ValueError("case ids repeat")
    return cases


# --- Scoring ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class CaseResult:
    case: EvalCase
    analysis: Analysis

    @property
    def predicted(self) -> tuple[str, str] | None:
        payload = self.analysis.payload
        if payload is None or not self.analysis.schema_valid:
            return None
        return payload["outcome"], payload["sub_label"]

    @property
    def label_correct(self) -> bool:
        return self.predicted == (self.case.expected.outcome, self.case.expected.sub_label)

    def field_matches(self) -> list[tuple[str, bool]]:
        got = (self.analysis.payload or {}).get("fields") or {} if self.predicted else {}
        return [(key, _same(value, got.get(key))) for key, value in self.case.expected.fields.items()]


def _same(expected: Any, actual: Any) -> bool:
    if isinstance(expected, str) and isinstance(actual, str):
        try:
            return datetime.fromisoformat(expected) == datetime.fromisoformat(actual)
        except ValueError:
            return expected.strip().casefold() == actual.strip().casefold()
    if isinstance(expected, list) and isinstance(actual, list):
        return sorted(map(str, expected)) == sorted(map(str, actual))
    return expected == actual


def _rate(part: int, whole: int) -> float:
    return round(part / whole, 4) if whole else 0.0


def _p95(values: Sequence[int]) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1)]


def summarise(results: Sequence[CaseResult]) -> dict[str, Any]:
    total = len(results)
    fields = [match for r in results for match in r.field_matches()]
    by_language: dict[str, list[CaseResult]] = defaultdict(list)
    for result in results:
        by_language[result.case.language].append(result)
    latencies = [sum(c.latency_ms for c in r.analysis.calls) for r in results]
    calls = [c for r in results for c in r.analysis.calls]
    return {
        "cases": total,
        "label_accuracy": _rate(sum(r.label_correct for r in results), total),
        "outcome_accuracy": _rate(
            sum(bool(r.predicted) and r.predicted[0] == r.case.expected.outcome for r in results), total
        ),
        "field_exact_match": _rate(sum(ok for _, ok in fields), len(fields)),
        "schema_valid_rate": _rate(sum(r.analysis.schema_valid for r in results), total),
        "repair_rate": _rate(sum(r.analysis.rounds > 1 for r in results), total),
        "review_rate": _rate(sum(r.analysis.status == "needs_review" for r in results), total),
        "failure_rate": _rate(sum(r.analysis.status == "failed" for r in results), total),
        "unclear_share": _rate(
            sum(bool(r.predicted) and r.predicted[0] == "unclear" for r in results), total
        ),
        "latency_ms_mean": round(sum(latencies) / total) if total else 0,
        "latency_ms_p95": _p95(latencies),
        "cost_inr": str(sum((c.cost_inr for c in calls), 0)),
        "input_tokens": sum(c.usage.input_tokens for c in calls),
        "output_tokens": sum(c.usage.output_tokens for c in calls),
        "label_accuracy_by_language": {
            language: _rate(sum(r.label_correct for r in group), len(group))
            for language, group in sorted(by_language.items())
        },
        "mistakes": [
            {
                "id": r.case.id,
                "expected": f"{r.case.expected.outcome}/{r.case.expected.sub_label}",
                "got": "/".join(r.predicted) if r.predicted else r.analysis.status,
                "fields": [key for key, ok in r.field_matches() if not ok],
                "errors": list(r.analysis.errors)[:3],
            }
            for r in results
            if not r.label_correct or not all(ok for _, ok in r.field_matches())
        ],
    }


class Gate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_label_accuracy: float
    min_schema_valid_rate: float
    max_failure_rate: float
    max_label_accuracy_drop: float
    max_field_match_drop: float


def check_gate(summary: dict[str, Any], gate: Gate, baseline: dict[str, Any] | None) -> list[str]:
    problems = []
    if summary["label_accuracy"] < gate.min_label_accuracy:
        problems.append(f"label accuracy {summary['label_accuracy']} is below {gate.min_label_accuracy}")
    if summary["schema_valid_rate"] < gate.min_schema_valid_rate:
        problems.append(
            f"schema validity {summary['schema_valid_rate']} is below {gate.min_schema_valid_rate}"
        )
    if summary["failure_rate"] > gate.max_failure_rate:
        problems.append(f"failure rate {summary['failure_rate']} is above {gate.max_failure_rate}")
    if baseline is not None:
        drop = baseline["label_accuracy"] - summary["label_accuracy"]
        if drop > gate.max_label_accuracy_drop:
            problems.append(f"label accuracy fell {drop:.4f} from the baseline {baseline['label_accuracy']}")
        field_drop = baseline["field_exact_match"] - summary["field_exact_match"]
        if field_drop > gate.max_field_match_drop:
            problems.append(
                f"field match fell {field_drop:.4f} from the baseline {baseline['field_exact_match']}"
            )
    return problems


# --- Running ---------------------------------------------------------------------------------


async def evaluate(
    cases: Sequence[EvalCase],
    analyser_for: Callable[[EvalCase], CallAnalyser],
    *,
    concurrency: int = 4,
) -> list[CaseResult]:
    semaphore = asyncio.Semaphore(concurrency)

    async def one(case: EvalCase) -> CaseResult:
        async with semaphore:
            analysis = await analyser_for(case).analyse(
                case.spec(), case.transcript(), case.contact, Attribution(None, "evaluation", None)
            )
        return CaseResult(case, analysis)

    return list(await asyncio.gather(*(one(case) for case in cases)))


def oracle_answer(case: EvalCase) -> dict[str, Any]:
    """The expected label with every other field filled in plainly: the answer a perfect model gives."""
    spec = case.spec()
    fields: dict[str, Any] = {}
    for key, schema in spec.outcome.fields_schema.get("properties", {}).items():
        kinds = schema.get("type")
        kinds = kinds if isinstance(kinds, list) else [kinds]
        default: Any = (
            None if "null" in kinds else [] if "array" in kinds else False if "boolean" in kinds else ""
        )
        fields[key] = case.expected.fields.get(key, default)
    for slot in case.transcript().booked_slots():
        fields["visit_slot"] = slot.isoformat()
    return {
        "outcome": case.expected.outcome,
        "sub_label": case.expected.sub_label,
        "confidence": 0.95,
        "language": case.language,
        "fields": fields,
        "summary": f"Oracle answer for {case.id}.",
        "next_action": spec.outcome.next_actions[0],
    }


def oracle_analyser(case: EvalCase, prompt_version: str) -> CallAnalyser:
    payload = json.dumps(oracle_answer(case))
    provider = ScriptedProvider("sarvam", lambda *_: ProviderReply(payload, "stop", TokenUsage(1000, 0, 150)))
    gateway = ModelGateway(model_registry(), {"sarvam": provider})
    return CallAnalyser(gateway, prompt_registry().get("call_analyser", prompt_version))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="reachloop.evals.call_analysis")
    parser.add_argument("--dataset", type=Path, default=EVAL_DIR / "dataset.jsonl")
    parser.add_argument("--gate", type=Path, default=EVAL_DIR / "gate.yaml")
    parser.add_argument("--baseline", type=Path, default=EVAL_DIR / "baseline.json")
    parser.add_argument("--prompt-version", default="1.0.0")
    parser.add_argument(
        "--oracle", action="store_true", help="Answer with the expected labels; no model calls"
    )
    parser.add_argument("--write-baseline", action="store_true", help="Store this run as the new baseline")
    parser.add_argument("--report", type=Path, help="Also write the full summary as JSON here")
    args = parser.parse_args(argv)

    cases = load_cases(args.dataset)
    if args.oracle:
        results = asyncio.run(evaluate(cases, lambda case: oracle_analyser(case, args.prompt_version)))
    else:
        from reachloop.config import get_settings
        from reachloop.llm.registry import model_registry
        from reachloop.runtime import build_analyser, build_providers

        settings = get_settings()
        registry = model_registry()
        providers = build_providers(settings, registry)
        if not providers:
            print(
                "No model provider has an API key; set REACHLOOP_SARVAM_API_KEY or use --oracle.",
                file=sys.stderr,
            )
            return 2
        analyser = build_analyser(
            settings.model_copy(update={"analyser_prompt_version": args.prompt_version}),
            ModelGateway(registry, providers),
        )
        results = asyncio.run(evaluate(cases, lambda _: analyser))

    summary = summarise(results)
    summary["prompt_version"] = args.prompt_version
    summary["mode"] = "oracle" if args.oracle else "live"
    gate = Gate.model_validate(yaml.safe_load(args.gate.read_text(encoding="utf-8")))
    baseline = None
    if args.baseline.exists() and not args.oracle:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    problems = check_gate(summary, gate, baseline)
    summary["gate"] = {"passed": not problems, "problems": problems}

    text = json.dumps(summary, indent=2, ensure_ascii=False)
    print(text)
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    if args.write_baseline:
        if args.oracle or problems:
            print("Not writing a baseline from an oracle or failing run.", file=sys.stderr)
            return 1
        args.baseline.write_text(text, encoding="utf-8")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
