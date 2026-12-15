"""Retrieval evaluation: does the agent's lookup tool find the passage that answers a question?

    python -m reachloop.evals.retrieval              # the configured embedder and reranker
    python -m reachloop.evals.retrieval --offline    # full-text search with the hashing embedder

It ingests the sample documents in evals/retrieval/documents through the same parsing, chunking,
embedding and hybrid search the product uses, asks every question in cases.jsonl, and reports
recall@3 (the answer is in one of the three passages returned), mean reciprocal rank and search
latency. Everything happens in one database transaction that is rolled back at the end, in a
throwaway workspace, so nothing is left behind. It refuses to run against production.

Exit codes: 0 the gate passed, 1 it failed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.config import get_settings
from reachloop.db.session import Database
from reachloop.knowledge.embeddings import Embedder, HashingEmbedder
from reachloop.knowledge.search import Reranker
from reachloop.runtime import build_embedder, build_reranker
from reachloop.security.crypto import LocalKeyWrapper
from reachloop.services.common import Actor, KeyRing
from reachloop.services.knowledge import KnowledgeService
from reachloop.services.workspaces import create_workspace
from reachloop.storage.objects import LocalObjectStore

EVAL_DIR = Path(__file__).resolve().parents[3] / "evals" / "retrieval"
EVALUATOR = Actor("system", "retrieval-eval", "owner")
TOP_K = 3


@dataclass(frozen=True)
class Case:
    id: str
    question: str
    expect: str


@dataclass
class CaseResult:
    id: str
    rank: int | None  # 1-based rank of the first passage holding the answer, None if not in the top 3
    latency_ms: float
    top: list[str] = field(default_factory=list)


@dataclass
class RetrievalReport:
    mode: str
    cases: int
    recall_at_3: float
    mrr: float
    p50_latency_ms: float
    p95_latency_ms: float
    misses: list[dict[str, Any]]
    gate_failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.gate_failures


def load_cases(path: Path = EVAL_DIR / "cases.jsonl") -> list[Case]:
    return [
        Case(**json.loads(line)) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def load_gate(mode: str, path: Path = EVAL_DIR / "gate.yaml") -> dict[str, float]:
    return dict(yaml.safe_load(path.read_text(encoding="utf-8"))[mode])


def _normal(text: str) -> str:
    return " ".join(text.casefold().split())


def _percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(share * len(ordered)) - 1))] if ordered else 0.0


def score(mode: str, results: list[CaseResult], cases: list[Case], gate: dict[str, float]) -> RetrievalReport:
    found = [r for r in results if r.rank is not None]
    latencies = [r.latency_ms for r in results]
    report = RetrievalReport(
        mode=mode,
        cases=len(results),
        recall_at_3=round(len(found) / len(results), 3) if results else 0.0,
        mrr=round(sum(1 / r.rank for r in found if r.rank) / len(results), 3) if results else 0.0,
        p50_latency_ms=round(_percentile(latencies, 0.5), 1),
        p95_latency_ms=round(_percentile(latencies, 0.95), 1),
        misses=[
            {"id": r.id, "question": c.question, "expect": c.expect, "top": r.top}
            for r, c in zip(results, cases, strict=True)
            if r.rank is None
        ],
    )
    if report.recall_at_3 < gate.get("recall_at_3", 0):
        report.gate_failures.append(f"recall@3 {report.recall_at_3} is below {gate['recall_at_3']}")
    if "p95_latency_ms" in gate and report.p95_latency_ms > gate["p95_latency_ms"]:
        report.gate_failures.append(
            f"p95 latency {report.p95_latency_ms} ms is above {gate['p95_latency_ms']} ms"
        )
    return report


def _read_documents(folder: Path) -> list[tuple[str, bytes]]:
    return [(path.name, path.read_bytes()) for path in sorted(folder.iterdir())]


async def run_eval(
    database_url: str,
    master_key: bytes,
    embedder: Embedder,
    *,
    reranker: Reranker | None = None,
    mode: str = "live",
    documents: Path = EVAL_DIR / "documents",
    cases: list[Case] | None = None,
) -> RetrievalReport:
    cases = cases if cases is not None else load_cases()
    db = Database(database_url, pool_size=1)
    results: list[CaseResult] = []
    try:
        with tempfile.TemporaryDirectory() as objects:
            wrapper = LocalKeyWrapper(master_key)
            service = KnowledgeService(
                KeyRing(wrapper), LocalObjectStore(Path(objects)), embedder, None, reranker=reranker
            )
            session = AsyncSession(db.engine, expire_on_commit=False)
            try:
                workspace = await create_workspace(
                    session, wrapper, name="retrieval evaluation (rolled back)"
                )
                knowledge = await service.create_set(session, EVALUATOR, workspace.id, name="evaluation")
                for name, content in _read_documents(documents):
                    prepared = await service.prepare_document(name, None, content)
                    await service.store_document(session, EVALUATOR, workspace.id, knowledge.id, prepared)
                for case in cases:
                    started = time.perf_counter()
                    passages = await service.search(session, knowledge.id, case.question, limit=TOP_K)
                    latency = (time.perf_counter() - started) * 1000
                    expect = _normal(case.expect)
                    rank = next((n for n, p in enumerate(passages, 1) if expect in _normal(p.content)), None)
                    results.append(CaseResult(case.id, rank, latency, [p.content[:120] for p in passages]))
            finally:
                await session.rollback()
                await session.close()
    finally:
        await db.dispose()
    return score(mode, results, cases, load_gate(mode))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m reachloop.evals.retrieval")
    parser.add_argument("--offline", action="store_true", help="hashing embedder and full-text search")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    args = parser.parse_args(argv)
    settings = get_settings()
    if settings.env == "prod":
        print("The retrieval evaluation does not run against production.", file=sys.stderr)
        return 2
    offline = args.offline or settings.embedding_provider == "hashing"
    embedder = HashingEmbedder() if offline else build_embedder(settings)
    reranker = None if offline else build_reranker(settings)
    report = asyncio.run(
        run_eval(
            settings.admin_database_url,
            settings.master_key_bytes,
            embedder,
            reranker=reranker,
            mode="offline" if offline else "live",
        )
    )
    if args.json:
        print(json.dumps({**asdict(report), "passed": report.passed}, indent=2, ensure_ascii=False))
    else:
        print(
            f"retrieval ({report.mode}): recall@3 {report.recall_at_3}, MRR {report.mrr}, "
            f"p50 {report.p50_latency_ms} ms, p95 {report.p95_latency_ms} ms over {report.cases} questions"
        )
        for miss in report.misses:
            print(f"  missed {miss['id']}: {miss['question']!r} (expected {miss['expect']!r})")
        for failure in report.gate_failures:
            print(f"  GATE: {failure}")
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
