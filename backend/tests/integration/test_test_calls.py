"""Test calls: a team phone can hear a campaign's agent before the platform has a number campaigns may use.

The platform's number here is an ordinary 080 landline with no declaration, which the dial checks
refuse for every campaign. A test call sets aside only those caller-ID checks, only for numbers on
REACHLOOP_TEST_CALL_NUMBERS, and runs on a separate "[test]" campaign so the real one is untouched.

Runs against the test database as the restricted application role. The clock is
Tue 8 Dec 2026, 11:00 IST.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import timedelta

import pytest
from pydantic import SecretStr

from reachloop.db.models import AuditEvent, CallAttempt, Campaign, CampaignContact, CampaignVersion, Contact
from reachloop.domain.calls.results import SystemOutcome
from reachloop.services.agent_calls import AgentCallService
from reachloop.services.calls import CallReport
from reachloop.services.campaigns import CampaignService
from reachloop.services.common import Actor, ServiceError
from reachloop.services.dial_facts import platform_number
from reachloop.services.dialler import DialJob, DispatchError
from reachloop.services.test_calls import WAIVED_CHECKS, TestCallService, allowed_numbers
from tests.factories import NOW
from tests.integration.conftest import auth
from tests.integration.test_mvp_loop import rows
from tests.integration.test_post_call_loop import ready_campaign

pytestmark = pytest.mark.integration

LANDLINE = "+918064271393"  # neither 140- nor 1600-series, and not declared
TEAM_PHONE = "+919810000099"


@dataclass
class FakeDispatcher:
    jobs: list[DialJob] = field(default_factory=list)
    fail: bool = False

    async def dispatch(self, job: DialJob) -> None:
        if self.fail:
            raise DispatchError("Sarvam refused the call: HTTP 422")
        self.jobs.append(job)


@pytest.fixture
def testing(app_container, settings):
    def make(
        *, dispatcher: FakeDispatcher | None = None, **changes
    ) -> tuple[TestCallService, FakeDispatcher]:
        configured = settings.model_copy(
            update={
                "env": "dev",
                "platform_caller_number": LANDLINE,
                "platform_caller_declaration_ref": None,
                "sarvam_agents_api_key": SecretStr("sarvam-agents-key"),
                "sarvam_org_id": "org1",
                "sarvam_workspace_id": "ws1",
                "sarvam_app_id": "reachloop-agent",
                "sarvam_app_version": 3,
                "sarvam_connection_id": "conn_platform",
                "test_call_numbers": f"{TEAM_PHONE}, 98100 00098",
                **changes,
            }
        )
        dispatcher = dispatcher or FakeDispatcher()
        service = TestCallService(
            configured,
            app_container.db,
            app_container.keyring,
            app_container.calls,
            AgentCallService(
                configured,
                app_container.keyring,
                app_container.calls,
                app_container.knowledge,
                app_container.templates,
            ),
            CampaignService(app_container.templates, platform_number=platform_number(configured)),
            dispatcher,
        )
        return service, dispatcher

    return make


async def test_a_team_phone_hears_the_agent_from_a_landline_without_touching_the_campaign(
    testing, client, admin_db, app_container, new_workspace
):
    workspace_id, key, campaign_id, _ = await ready_campaign(client, admin_db, new_workspace)
    service, dispatcher = testing()
    campaign = uuid.UUID(campaign_id)

    call = await service.place(workspace_id, campaign, phone="98100 00099", name="Tester", now=NOW)

    [job] = dispatcher.jobs
    assert job.attempt_id == call.attempt_id
    assert job.context.caller_number == LANDLINE  # the campaign's own caller ID is not used
    assert job.context.connection_id == "conn_platform"
    assert job.context.call_to == TEAM_PHONE
    assert job.context.contact_name == "Tester"
    assert job.context.prompt_ref.startswith("voice_agent@")  # the real, versioned prompt
    assert job.token

    [attempt] = await rows(admin_db, workspace_id, CallAttempt, CallAttempt.id == call.attempt_id)
    assert attempt.campaign_id == call.test_campaign_id != campaign
    [test] = await rows(admin_db, workspace_id, Campaign, Campaign.id == call.test_campaign_id)
    assert (test.name, test.status, test.current_version) == ("[test] 2027-28 intake", "archived", 1)
    [version] = await rows(admin_db, workspace_id, CampaignVersion, CampaignVersion.campaign_id == test.id)
    assert version.spec["caller_id_ids"] == []

    # The real campaign gained no version, contact or attempt.
    [real] = await rows(admin_db, workspace_id, Campaign, Campaign.id == campaign)
    assert real.current_version == 1
    assert await rows(admin_db, workspace_id, CallAttempt, CallAttempt.campaign_id == campaign) == []
    real_links = await rows(admin_db, workspace_id, CampaignContact, CampaignContact.campaign_id == campaign)
    assert len(real_links) == 5
    audits = await rows(admin_db, workspace_id, AuditEvent, AuditEvent.action == "call.test_call_started")
    assert len(audits) == 1 and "98100" not in str(audits[0].data)

    # One at a time: a second test call waits for the first to report.
    with pytest.raises(ServiceError) as busy:
        await service.place(
            workspace_id, campaign, phone=TEAM_PHONE, name=None, now=NOW + timedelta(minutes=1)
        )
    assert busy.value.code == "test_call_in_progress"

    # Once it reports, the next test call reuses the same version and contact.
    async with admin_db.tenant(workspace_id) as session:  # what Sarvam's result webhook does
        await app_container.calls.record_result(
            session,
            Actor("system", "sarvam", "owner"),
            workspace_id,
            call.attempt_id,
            CallReport(system_outcome=SystemOutcome.NO_ANSWER, ended_at=NOW + timedelta(minutes=1)),
            now=NOW + timedelta(minutes=1),
        )
    again = await service.place(
        workspace_id, campaign, phone=TEAM_PHONE, name=None, now=NOW + timedelta(minutes=2)
    )
    assert (again.test_campaign_id, again.version) == (call.test_campaign_id, 1)
    contacts = await rows(admin_db, workspace_id, Contact, Contact.phone_last4 == "0099")
    assert len(contacts) == 1


async def test_only_listed_phones_outside_production_and_ready_campaigns(
    testing, client, admin_db, new_workspace
):
    workspace_id, key, campaign_id, _ = await ready_campaign(client, admin_db, new_workspace)
    campaign = uuid.UUID(campaign_id)

    service, dispatcher = testing()
    with pytest.raises(ServiceError) as stranger:
        await service.place(workspace_id, campaign, phone="9810000001", name=None, now=NOW)  # a parent
    assert stranger.value.code == "number_not_allowed"

    service, _ = testing(env="prod")
    with pytest.raises(ServiceError) as prod:
        await service.place(workspace_id, campaign, phone=TEAM_PHONE, name=None, now=NOW)
    assert prod.value.code == "test_calls_disabled"

    # A draft that fails any check other than the calling number is not tested.
    bare = (await client.post("/v1/campaigns", json={"name": "No knowledge"}, headers=auth(key))).json()
    service, _ = testing()
    with pytest.raises(ServiceError) as unready:
        await service.place(workspace_id, uuid.UUID(bare["id"]), phone=TEAM_PHONE, name=None, now=NOW)
    assert unready.value.code == "campaign_not_ready"
    codes = {d["code"] for d in unready.value.details}
    assert "knowledge_missing" in codes and not codes & WAIVED_CHECKS

    # A phone that asked not to be called is never rung, test or not.
    stop = await client.post(
        "/v1/opt-outs", json={"phone": "9810000098", "reason": "test"}, headers=auth(key)
    )
    assert stop.status_code in (200, 201), stop.text
    with pytest.raises(ServiceError) as opted:
        await service.place(workspace_id, campaign, phone="9810000098", name=None, now=NOW)
    assert opted.value.code == "opted_out"
    assert dispatcher.jobs == []


async def test_a_call_sarvam_refuses_is_closed_at_once(testing, client, admin_db, new_workspace):
    workspace_id, _, campaign_id, _ = await ready_campaign(client, admin_db, new_workspace)
    service, _ = testing(dispatcher=FakeDispatcher(fail=True))
    with pytest.raises(DispatchError):
        await service.place(workspace_id, uuid.UUID(campaign_id), phone=TEAM_PHONE, name=None, now=NOW)
    [attempt] = await rows(admin_db, workspace_id, CallAttempt, CallAttempt.contact_id.is_not(None))
    assert attempt.system_outcome == SystemOutcome.PLATFORM_FAILURE.value
    # ...so the next try is not held up as "in progress".
    service, dispatcher = testing()
    await service.place(workspace_id, uuid.UUID(campaign_id), phone=TEAM_PHONE, name=None, now=NOW)
    assert len(dispatcher.jobs) == 1


def test_the_allow_list_reads_any_way_a_number_is_written(settings):
    configured = settings.model_copy(update={"test_call_numbers": " 98100 00099,+91 98100-00098 ,"})
    assert allowed_numbers(configured) == {"+919810000099", "+919810000098"}
    assert allowed_numbers(settings.model_copy(update={"test_call_numbers": None})) == frozenset()
    with pytest.raises(ValueError, match="REACHLOOP_TEST_CALL_NUMBERS"):
        allowed_numbers(settings.model_copy(update={"test_call_numbers": "not-a-phone"}))
