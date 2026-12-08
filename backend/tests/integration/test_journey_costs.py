"""Cost to serve, end to end: every step of a journey records its vendor lines, and the operator's
analysis rolls them up per step, per journey and per campaign beside what the workspace was charged.

Runs against the test database. The agent reports through the agent service, the journey worker
runs with a scripted model and the recording WhatsApp sender. The clock is Tue 8 Dec 2026, 11:00 IST.
"""

from __future__ import annotations

import argparse
import csv
import uuid
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import update

from reachloop import cli
from reachloop.agent.contract import CallResult, UsageReport
from reachloop.costs.rates import rate_card
from reachloop.db.models import JourneyJob, UsageRecord
from reachloop.domain.calls.results import SystemOutcome
from reachloop.llm.registry import model_registry
from reachloop.services import cost_analysis
from reachloop.services.cost_analysis import Scope
from tests.factories import NOW, answer, make_transcript
from tests.integration import test_post_call_loop
from tests.integration.conftest import auth
from tests.integration.test_post_call_loop import Clock, dial, ready_campaign

pytestmark = pytest.mark.integration

make_runner = test_post_call_loop.make_runner  # the post-call tests' runner fixture, shared

FEES = b"# Fees 2027-28\nGrade 6 tuition is Rs 85,000 per year, payable in two instalments.\n"


@pytest.fixture
async def campaign(client, admin_db, new_workspace):
    ready = await ready_campaign(client, admin_db, new_workspace)
    yield ready
    # The journey worker takes due jobs from every workspace; leave none behind for other tests.
    async with admin_db.tenant(ready[0]) as session:
        await session.execute(
            update(JourneyJob)
            .where(JourneyJob.workspace_id == ready[0], JourneyJob.status.in_(("scheduled", "running")))
            .values(status="skipped")
        )


async def agent_report(container, workspace_id, attempt_id, result: CallResult, at) -> None:
    async with container.db.tenant(workspace_id) as session:
        await container.agent_calls.report(session, attempt_id, result, now=at)


def total(rows, column: str = "cost_inr") -> Decimal:
    return sum((Decimal(r[column]) for r in rows), Decimal(0))


async def test_every_step_of_a_journey_is_costed_and_rolled_up(
    campaign, admin_db, app_container, make_runner, settings, tmp_path, monkeypatch
):
    workspace_id, _, campaign_id, contacts = campaign
    ramesh, leela = contacts["Ramesh Nair"], contacts["Leela Menon"]
    clock = Clock(NOW + timedelta(minutes=3))
    runner, _, _ = make_runner(answer(), clock=clock)

    # Ramesh answers after ten seconds of ringing and talks for 150 seconds.
    talked = await dial(app_container, workspace_id, campaign_id, ramesh, NOW)
    spoke = CallResult(
        system_outcome=SystemOutcome.CONNECTED,
        answered_at=NOW + timedelta(seconds=10),
        ended_at=NOW + timedelta(seconds=160),
        amd_result="human",
        transcript=make_transcript(talked),
        usage=UsageReport(
            stt_seconds=150,
            stt_model="saaras:v4",
            tts_characters=1200,
            tts_characters_by_model={"bulbul:v4-flash": 1200},
            llm_input_tokens=9000,
            llm_output_tokens=400,
            session_seconds=165,
            sip_seconds=160,
        ),
    )
    for _ in range(2):  # the same report twice records its lines once
        await agent_report(app_container, workspace_id, talked, spoke, clock.now)

    # Leela's phone rings out: nobody is charged, but the ringing still cost us.
    missed = await dial(app_container, workspace_id, campaign_id, leela, NOW)
    rang = CallResult(
        system_outcome=SystemOutcome.NO_ANSWER,
        ended_at=NOW + timedelta(seconds=32),
        sip_status=480,
        usage=UsageReport(session_seconds=34, sip_seconds=31),
    )
    for _ in range(2):
        await agent_report(app_container, workspace_id, missed, rang, clock.now)

    assert await runner.run_until_idle() == 3  # analysis, then the confirmation and the task

    scope = Scope(workspace_id=workspace_id, campaign_id=uuid.UUID(campaign_id))
    async with admin_db.tenant(workspace_id) as session:
        lines = [line async for line in cost_analysis.iter_lines(session, scope)]
        steps = await cost_analysis.steps(session, scope)
        journeys = {j["contact_id"]: j for j in await cost_analysis.journeys(session, scope)}
        summary = await cost_analysis.campaign_summary(session, uuid.UUID(campaign_id))
        detail = await cost_analysis.journey_detail(session, uuid.UUID(campaign_id), ramesh)

    # Lines: each names its journey and step.
    by_step: dict[tuple[str, str], list[dict]] = {}
    for line in lines:
        assert line["campaign_id"] == campaign_id and line["price_version"] is not None
        by_step.setdefault((line["step"], line["contact_id"]), []).append(line)
    assert sorted(line["kind"] for line in by_step["call", str(ramesh)]) == [
        "livekit:agent_session",
        "livekit:noise_cancellation",
        "livekit:sip",
        "llm:voice_agent",
        "telephony:sip_trunk",
        "voice:stt",
        "voice:tts",
    ]
    assert sorted(line["kind"] for line in by_step["call", str(leela)]) == [
        "livekit:agent_session",
        "livekit:noise_cancellation",
        "livekit:sip",
    ]
    [analysis] = by_step["analyse_call", str(ramesh)]
    assert analysis["call_attempt_id"] == str(talked) and analysis["journey_job_id"] is not None
    assert analysis["kind"] == "llm:call_analysis" and analysis["unit"] == "token"
    assert analysis["price_version"] == model_registry().version
    [message] = by_step["playbook:send_whatsapp", str(ramesh)]
    assert (message["kind"], message["cost_inr"]) == ("whatsapp:utility", Decimal("0.115000"))
    assert message["price_version"] == rate_card().version

    # Steps: every dial and job, priced or free, each the sum of its own lines.
    ramesh_steps = [s for s in steps if s["contact_id"] == str(ramesh)]
    assert ramesh_steps[0]["step"] == "call" and ramesh_steps[-1]["status"] == "scheduled"  # the reminder
    assert sorted(s["step"] for s in ramesh_steps) == [
        "analyse_call",
        "call",
        "playbook:create_task",
        "playbook:send_whatsapp",
        "playbook:send_whatsapp",
    ]
    for step in steps:
        own = [line for line in lines if line["step_id"] == step["step_id"]]
        assert Decimal(step["cost_inr"]) == total(own), step["step"]
        assert Decimal(step["cost_inr"]) == sum(Decimal(step[c]) for c in cost_analysis.CATEGORY_COLUMNS)
    call_step = ramesh_steps[0]
    assert (call_step["connected_seconds"], call_step["charged_inr"]) == (150, Decimal("12.5000"))
    assert call_step["telephony_inr"] == Decimal("1.250000")  # 150 connected seconds at ₹0.50 a minute

    # Journeys: one per contact, each the sum of its steps, beside what the workspace paid.
    assert len(journeys) == 5
    hot, cold = journeys[str(ramesh)], journeys[str(leela)]
    assert (
        total(ramesh_steps)
        == hot["cost_inr"]
        == total(by_step["call", str(ramesh)]) + analysis["cost_inr"] + message["cost_inr"]
    )
    assert (hot["dials"], hot["answered"], hot["connected_seconds"], hot["steps"]) == (1, 1, 150, 5)
    assert hot["charged_inr"] == Decimal("12.6150")  # ₹12.50 for 150 s at ₹5, plus the message at cost
    assert hot["margin_inr"] == hot["charged_inr"] - hot["cost_inr"] > 0
    assert (cold["dials"], cold["answered"], cold["charged_inr"]) == (1, 0, Decimal(0))
    assert cold["margin_inr"] == -cold["cost_inr"] < 0
    others = [j for c, j in journeys.items() if c not in (str(ramesh), str(leela))]
    assert {(j["dials"], j["cost_inr"]) for j in others} == {(0, Decimal(0))}

    # The campaign: totals, unit costs, cost by kind and by step.
    assert summary["cost_inr"] == total(lines) == total(journeys.values())
    assert (summary["journeys"], summary["journeys_reached"], summary["dials"]) == (5, 1, 2)
    assert summary["connected_minutes"] == Decimal("2.5")
    assert summary["charged_inr"] == Decimal("12.6150")
    per_minute = (summary["cost_inr"] - summary["whatsapp_inr"]) / Decimal("2.5")
    assert summary["cost_per_connected_minute_inr"] == per_minute.quantize(Decimal("0.0001"))
    assert summary["by_step"]["call"]["steps"] == 2
    assert summary["by_step"]["playbook:create_task"]["cost_inr"] == 0
    assert summary["by_kind"]["telephony:sip_trunk"]["quantity"] == 150
    assert summary["price_versions"] == sorted([rate_card().version, model_registry().version])
    assert [len(s["lines"]) for s in detail["journey_steps"] if s["step"] == "call"] == [7]

    # The operator's CSV export: the same figures, and no names or numbers.
    monkeypatch.setattr(cli, "get_settings", lambda: settings)
    out = tmp_path / "journeys.csv"
    args = argparse.Namespace(
        level="journeys",
        out=str(out),
        workspace=str(workspace_id),
        campaign=campaign_id,
        since=None,
        until=None,
    )
    await cli._costs_export(args)
    text = out.read_text(encoding="utf-8")
    exported = list(csv.DictReader(text.splitlines()))
    assert list(exported[0]) == list(cost_analysis.JOURNEY_COLUMNS) and len(exported) == 5
    assert {r["contact_id"]: Decimal(r["cost_inr"]) for r in exported}[str(ramesh)] == hot["cost_inr"]
    assert "Ramesh" not in text and "9810000001" not in text
    args.level, args.out = "lines", str(tmp_path / "lines.csv")
    await cli._costs_export(args)
    assert len((tmp_path / "lines.csv").read_text(encoding="utf-8").splitlines()) == len(lines) + 1


async def test_knowledge_embeddings_are_costed_to_the_knowledge_set(client, admin_db, new_workspace):
    workspace_id, key = await new_workspace(name="Embedding School")
    h = auth(key)
    created = (await client.post("/v1/knowledge-sets", json={"name": "Admissions"}, headers=h)).json()
    base = f"/v1/knowledge-sets/{created['id']}"
    upload = await client.post(
        f"{base}/documents", files={"file": ("fees.md", FEES, "text/markdown")}, headers=h
    )
    assert upload.status_code == 201, upload.text
    assert (
        await client.post(f"{base}/search", json={"query": "grade 6 tuition"}, headers=h)
    ).status_code == 200

    async with admin_db.tenant(workspace_id) as session:
        lines = [line async for line in cost_analysis.iter_lines(session, Scope(workspace_id=workspace_id))]
    assert [line["kind"] for line in lines] == ["embedding:knowledge_ingest", "embedding:knowledge_search"]
    for line in lines:
        assert (line["source_type"], line["source_id"], line["step"]) == (
            "knowledge_set",
            created["id"],
            "knowledge_set",
        )
        assert line["campaign_id"] is None and line["unit"] == "token" and line["quantity"] > 0
        assert line["model"] == "hashing-v1" and line["cost_inr"] == 0  # a self-hosted model: tokens, no fee


async def test_usage_lines_are_confined_to_their_workspace(client, new_workspace, app_container):
    first, first_key = await new_workspace(name="First")
    second, _ = await new_workspace(name="Second")
    created = (
        await client.post("/v1/knowledge-sets", json={"name": "Private"}, headers=auth(first_key))
    ).json()
    await client.post(
        f"/v1/knowledge-sets/{created['id']}/documents",
        files={"file": ("fees.md", FEES, "text/markdown")},
        headers=auth(first_key),
    )
    # The application role sees another workspace's cost lines only from inside that workspace.
    async with app_container.db.tenant(second) as session:
        assert [line async for line in cost_analysis.iter_lines(session, Scope())] == []
    async with app_container.db.tenant(first) as session:
        seen = [line async for line in cost_analysis.iter_lines(session, Scope())]
    assert {line["workspace_id"] for line in seen} == {str(first)}
    assert UsageRecord.__table__.c.cost_inr.type.scale == 6
