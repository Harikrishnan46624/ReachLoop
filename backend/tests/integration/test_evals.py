"""The offline evaluations that need the database run with the integration tests, so CI gates on them."""

from __future__ import annotations

import pytest

from reachloop.evals.retrieval import run_eval
from reachloop.knowledge.embeddings import HashingEmbedder
from tests.integration.conftest import ADMIN_URL

pytestmark = pytest.mark.integration


async def test_retrieval_meets_the_offline_gate(migrated, settings):
    report = await run_eval(ADMIN_URL, settings.master_key_bytes, HashingEmbedder(), mode="offline")
    assert report.passed, report.gate_failures
    assert report.cases == 20
