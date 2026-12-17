"""Growth and savings end to end: attendance and no-shows, lead scores and counsellors, admission
stages and the funnel past "visit booked", lead intake, reactivation and the Insights reports.

The clock starts at Tue 8 Dec 2026, 11:00 IST; the hot-lead caller books the Saturday 10:30 visit.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta

import pytest
from pydantic import SecretStr

from reachloop.channels.meta_leads import RecordingLeadFetcher
from reachloop.db.models import (
    AdmissionRecord,
    AuditEvent,
    CampaignContact,
    Contact,
    JourneyJob,
    LeadIntake,
    Task,
    VisitBooking,
    VisitSlot,
)
from reachloop.services.workspaces import issue_api_key
from tests.factories import NOW, VISIT, answer, ist
from tests.integration import test_post_call_loop
from tests.integration.conftest import auth
from tests.integration.test_post_call_loop import (
    Clock,
    connected,
    dial,
    report,
    rows,
)

pytestmark = pytest.mark.integration

make_runner = test_post_call_loop.make_runner
campaign = test_post_call_loop.campaign

AFTER_VISIT = ist(2026, 12, 13, 12, 0)  # Sunday noon: Saturday's visit is over, not yet a day past


async def _hot_lead_books(app_container, make_runner, workspace_id, campaign_id, contact_id) -> datetime:
    """The contact is called, books Saturday's visit, and is analysed; returns the clock after."""
    clock = Clock(NOW + timedelta(minutes=3))
    runner, _, _ = make_runner(answer(), clock=clock)
    attempt = await dial(app_container, workspace_id, campaign_id, contact_id, NOW)
    # The agent books the visit during the call, as its book_visit tool does.
    async with app_container.db.tenant(workspace_id) as session:
        starts = datetime.fromisoformat(VISIT)
        slot = VisitSlot(
            workspace_id=workspace_id,
            campaign_id=uuid.UUID(campaign_id),
            starts_at=starts,
            ends_at=starts + timedelta(minutes=90),
            booked=2,
        )
        session.add(slot)
        await session.flush()
        session.add(
            VisitBooking(
                workspace_id=workspace_id,
                slot_id=slot.id,
                contact_id=contact_id,
                campaign_id=uuid.UUID(campaign_id),
                call_attempt_id=attempt,
                visitors=2,
            )
        )
    await report(app_container, workspace_id, attempt, connected(attempt), clock.now)
    await runner.run_until_idle()
    return clock.now


async def test_a_visit_is_marked_the_family_scored_assigned_and_followed_to_enrolment(
    campaign, client, admin_db, app_container, make_runner, monkeypatch
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    ramesh, leela = contacts["Ramesh Nair"], contacts["Leela Menon"]

    # Two counsellors; Priya signs in with a counsellor key of her own.
    async with admin_db.unscoped() as session:
        priya_key, priya_key_row = await issue_api_key(session, workspace_id, name="priya", role="counsellor")
    anand = (await client.post("/v1/counsellors", json={"name": "Anand"}, headers=h)).json()
    priya = (
        await client.post(
            "/v1/counsellors", json={"name": "Priya", "api_key_id": str(priya_key_row.id)}, headers=h
        )
    ).json()
    assert (await client.post("/v1/counsellors", json={"name": "priya"}, headers=h)).status_code == 409
    keys = (await client.get("/v1/console-keys", headers=h)).json()
    assert {k["name"] for k in keys} >= {"owner", "priya"} and all("key_hash" not in k for k in keys)
    assert (await client.get("/v1/console-keys", headers=auth(priya_key))).status_code == 403
    me = (await client.get("/v1/counsellors/me", headers=auth(priya_key))).json()
    assert me["id"] == priya["id"]

    # A hot lead who books a visit is scored hot and given to the least busy counsellor (Anand,
    # by name, as neither has work yet); the counsellor's task follows the family.
    await _hot_lead_books(app_container, make_runner, workspace_id, campaign_id, ramesh)
    [contact] = await rows(app_container, workspace_id, Contact, Contact.id == ramesh)
    assert contact.lead_tier == "hot" and contact.lead_score >= 70
    assert str(contact.counsellor_id) == anand["id"]
    assert any(r["reason"] for r in contact.lead_score_reasons)
    [task] = await rows(app_container, workspace_id, Task, Task.contact_id == ramesh)
    assert str(task.counsellor_id) == anand["id"]

    people = (await client.get("/v1/contacts", params={"lead_tier": "hot"}, headers=h)).json()
    assert [(p["name"], p["counsellor_name"]) for p in people["items"]] == [("Ramesh Nair", "Anand")]
    assert (await client.get("/v1/contacts", params={"lead_tier": "cold"}, headers=h)).json()["total"] == 0

    # The family is handed to Priya; her "mine" list now holds the task, Anand's is empty.
    moved = await client.put(
        f"/v1/contacts/{ramesh}/counsellor", json={"counsellor_id": priya["id"]}, headers=h
    )
    assert moved.status_code == 200, moved.text
    mine = (await client.get("/v1/tasks", params={"assigned": "mine"}, headers=auth(priya_key))).json()
    assert [t["id"] for t in mine] == [str(task.id)] and mine[0]["counsellor_id"] == priya["id"]
    assert (await client.get("/v1/tasks", params={"counsellor_id": anand["id"]}, headers=h)).json() == []
    owner_mine = await client.get("/v1/tasks", params={"assigned": "mine"}, headers=h)
    assert owner_mine.status_code == 409 and owner_mine.json()["error"]["code"] == "no_counsellor"

    # A visit cannot be marked before its time.
    [booking] = await rows(app_container, workspace_id, VisitBooking, VisitBooking.contact_id == ramesh)
    early = await client.patch(f"/v1/visit-bookings/{booking.id}", json={"status": "attended"}, headers=h)
    assert early.status_code == 409 and early.json()["error"]["code"] == "visit_not_started"

    # Sunday noon: the visit is over. The family did not come: the no-show follow-ups are planned.
    monkeypatch.setattr(app_container, "clock", lambda: AFTER_VISIT)
    listed = (await client.get("/v1/visit-bookings", headers=h)).json()
    [row] = [b for b in listed if b["id"] == str(booking.id)]
    assert (row["contact_name"], row["phone_masked"], row["starts_at"][:16]) == (
        "Ramesh Nair",
        "******0001",
        datetime.fromisoformat(VISIT)
        .astimezone(datetime.fromisoformat(row["starts_at"]).tzinfo)
        .isoformat()[:16],
    )
    no_show = await client.patch(
        f"/v1/visit-bookings/{booking.id}", json={"status": "no_show"}, headers=auth(priya_key)
    )
    assert no_show.status_code == 200, no_show.text
    assert (no_show.json()["status"], no_show.json()["attendance_marked_via"]) == ("no_show", "console")
    steps = await rows(
        app_container,
        workspace_id,
        JourneyJob,
        JourneyJob.idempotency_key.like(f"playbook:no_show:{booking.id}:%"),
        order=JourneyJob.run_at,
    )
    assert [(j.step["template"], j.status) for j in steps] == [
        ("visit_missed", "scheduled"),
        (None, "scheduled"),
    ]
    assert steps[0].run_at == AFTER_VISIT + timedelta(minutes=60)
    [after_no_show] = await rows(app_container, workspace_id, Contact, Contact.id == ramesh)
    assert after_no_show.lead_score < contact.lead_score

    # They did come after all (the desk marked the wrong family): the no-show steps are dropped.
    attended = await client.patch(
        f"/v1/visit-bookings/{booking.id}", json={"status": "attended", "actual_visitors": 3}, headers=h
    )
    assert attended.json()["status"] == "attended" and attended.json()["actual_visitors"] == 3
    steps = await rows(
        app_container,
        workspace_id,
        JourneyJob,
        JourneyJob.idempotency_key.like(f"playbook:no_show:{booking.id}:%"),
    )
    assert {j.status for j in steps} == {"skipped"}
    marks = await rows(
        app_container,
        workspace_id,
        AuditEvent,
        AuditEvent.action == "visit.attendance_marked",
        order=AuditEvent.id,
    )
    assert [(m.data["from"], m.data["to"]) for m in marks] == [("booked", "no_show"), ("no_show", "attended")]

    # Admission stages: applied, then joined; the campaign that called them gets the credit.
    bad = await client.post(
        f"/v1/contacts/{ramesh}/admissions", json={"stage": "lost", "occurred_on": "2026-12-14"}, headers=h
    )
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "lost_reason_required"
    applied = await client.post(
        f"/v1/contacts/{ramesh}/admissions", json={"stage": "applied", "occurred_on": "2026-12-13"}, headers=h
    )
    assert applied.status_code == 200 and applied.json()["created"]
    assert applied.json()["record"]["attributed_campaign_id"] == campaign_id
    again = await client.post(
        f"/v1/contacts/{ramesh}/admissions", json={"stage": "applied", "occurred_on": "2026-12-13"}, headers=h
    )
    assert not again.json()["created"] and again.json()["record"]["id"] == applied.json()["record"]["id"]
    joined = await client.post(
        f"/v1/contacts/{ramesh}/admissions",
        json={"stage": "joined", "occurred_on": "2026-12-13", "external_ref": "ROLL-1142"},
        headers=auth(priya_key),
    )
    assert joined.status_code == 200, joined.text
    [enrolled] = await rows(app_container, workspace_id, Contact, Contact.id == ramesh)
    assert (enrolled.admission_stage, enrolled.lead_score) == ("joined", 100)
    future = await client.post(
        f"/v1/contacts/{ramesh}/admissions",
        json={"stage": "fee_paid", "occurred_on": "2027-01-30"},
        headers=h,
    )
    assert future.status_code == 422

    # Leela's stage comes from the admissions office's sheet; an unknown number is reported.
    sheet = (
        "Mobile,Status,Date,Reason\n"
        "98100 00002,Not joining,10/12/2026,Fees too high\n"
        "9899999999,Enrolled,10/12/2026,\n"
        "9810000003,Maybe,10/12/2026,\n"
    )
    imported = await client.post(
        "/v1/admission-imports", files={"file": ("admissions.csv", sheet.encode(), "text/csv")}, headers=h
    )
    assert imported.status_code == 200, imported.text
    result = imported.json()
    assert (result["rows"], result["recorded"], result["unmatched"], result["invalid"]) == (3, 1, 1, 1)
    [lost] = await rows(app_container, workspace_id, AdmissionRecord, AdmissionRecord.contact_id == leela)
    assert (lost.stage, lost.lost_reason, lost.source) == ("lost", "fees", "import")

    # The funnel now runs past the visit, with what the data's completeness allows.
    funnel = (await client.get(f"/v1/campaigns/{campaign_id}/analytics", headers=h)).json()
    assert funnel["visits"]["attended"] == 1 and funnel["visits"]["no_show"] == 0
    assert {k: funnel["admissions"][k] for k in ("applied", "fee_paid", "joined", "lost")} == {
        "applied": 1,
        "fee_paid": 1,  # joined implies the stages before it
        "joined": 1,
        # Leela was never reached by the campaign, so her stage is not credited to it.
        "lost": 0,
    }
    assert funnel["admissions"]["lost_by_reason"] == {}
    assert lost.attributed_campaign_id is None
    assert funnel["completeness"]["admissions"] == 1.0
    assert funnel["spend_inr"]["per_enrolment"] == funnel["spend_inr"]["total"]
    # The family funnel counts Ramesh once, at every step up to joined; the rest were never tried.
    stages = {s["key"]: s for s in funnel["stages"]["steps"]}
    counts = [s["count"] for s in funnel["stages"]["steps"]]
    assert counts == sorted(counts, reverse=True) and counts[0] == funnel["contacts"]["total"]
    assert {k: stages[k]["count"] for k in ("talked", "interested", "visit_booked", "visited", "joined")} == {
        "talked": 1,
        "interested": 1,
        "visit_booked": 1,
        "visited": 1,
        "joined": 1,
    }
    assert stages["visited"]["rate"] == 1.0 and stages["joined"]["stuck"] == 1
    assert stages["listed"]["stuck"] == funnel["contacts"]["total"] - stages["worked"]["count"]
    # The recorded call was free, so no cost per family is shown rather than ₹0.
    assert funnel["spend_inr"]["total"] == "0.00" and stages["joined"]["cost_per_family_inr"] is None
    assert funnel["experiment"] is None
    # The week by week trend ends with this week (the clock's Sunday) and holds Ramesh's call and join.
    weekly = funnel["weekly"]
    assert len(weekly) == 8 and weekly[-1]["week_start"] == "2026-12-07"
    assert (weekly[-1]["talked"], weekly[-1]["joined"]) == (1, 1)
    assert sum(w["joined"] for w in weekly) == 1
    # No fee set yet: no return to show.
    assert funnel["returns"]["fee_value_inr"] is None and funnel["returns"]["joined"] == 1

    # Each funnel group opens as a list of those families on the People page.
    def people(**query):
        return client.get("/v1/contacts", params={"campaign_id": campaign_id, **query}, headers=h)

    joined_list = (await people(funnel_group="joined")).json()
    assert [p["contact_id"] for p in joined_list["items"]] == [str(ramesh)]
    not_tried = (await people(funnel_group="not_tried")).json()
    assert not_tried["total"] == stages["listed"]["stuck"] and str(ramesh) not in {
        p["contact_id"] for p in not_tried["items"]
    }
    assert (await people(funnel_group="missed_visit")).json()["total"] == 0
    no_campaign = await client.get("/v1/contacts", params={"funnel_group": "joined"}, headers=h)
    assert no_campaign.status_code == 422 and no_campaign.json()["error"]["code"] == "campaign_required"

    # With the average first-year fee set, the campaign shows what its admissions are worth.
    settings = await client.put(
        "/v1/growth-settings",
        json={"average_first_year_fee_inr": 85000, "baseline_cost_per_admission_inr": 12000},
        headers=h,
    )
    assert settings.status_code == 200, settings.text
    returns = (await client.get(f"/v1/campaigns/{campaign_id}/analytics", headers=h)).json()["returns"]
    assert returns["average_fee_inr"] == "85000.00" and returns["fee_value_inr"] == "85000.00"
    # Nothing was spent, so there is no multiple, and the saving is the whole old cost.
    assert returns["return_multiple"] is None and returns["saved_vs_baseline_inr"] == "12000.00"
    assert returns["trusted"] is True

    # A mistaken stage is voided, not deleted; the family's stage steps back.
    voided = await client.post(f"/v1/admission-records/{joined.json()['record']['id']}/void", headers=h)
    assert voided.json()["voided_at"] is not None
    history = (await client.get(f"/v1/contacts/{ramesh}/admissions", headers=h)).json()
    assert [(r["stage"], r["voided_at"] is None) for r in history] == [("joined", False), ("applied", True)]
    journey = (await client.get(f"/v1/contacts/{ramesh}", headers=h)).json()
    assert (
        journey["contact"]["admission_stage"] == "applied"
        and journey["contact"]["counsellor_name"] == "Priya"
    )
    assert journey["visits"][0]["actual_visitors"] == 3

    # The export carries what happened after the call.
    export = await client.get(f"/v1/campaigns/{campaign_id}/export.csv", headers=h)
    lines = export.text.splitlines()
    assert lines[0].endswith("visit_at,visit_status,admission_stage,admission_stage_on")
    [ramesh_row] = [line for line in lines if line.startswith("Ramesh Nair")]
    assert ramesh_row.endswith(",attended,applied,2026-12-13")

    # Insights: the value, the reasons and the counsellors.
    value = (await client.get("/v1/insights/value", params={"days": 30}, headers=h)).json()
    assert value["work"]["calls_connected"] == 1 and float(value["time_saved"]["hours"]) > 0, value
    assert value["results"]["visits_attended"] == 1 and value["results"]["admissions_joined"] == 0
    reasons = (await client.get("/v1/insights/reasons", headers=h)).json()
    assert reasons["lost"] == [{"reason": "fees", "label": "Fees", "count": 1}]
    report_ = (await client.get("/v1/insights/counsellors", headers=h)).json()
    by_name = {c["name"]: c for c in report_["counsellors"]}
    assert by_name["Priya"]["families"] == 1 and by_name["Priya"]["visits_attended"] == 1
    assert by_name["Anand"]["families"] == 0
    times = (await client.get("/v1/insights/call-times", headers=h)).json()
    assert times["bands"] == [{"band": "morning", "dials": 1, "picked_up": 1, "rate": 1.0, "trusted": False}]

    # Deactivating Priya hands her family back; a viewer cannot change counsellors.
    off = await client.patch(f"/v1/counsellors/{priya['id']}", json={"active": False}, headers=h)
    assert off.json()["active"] is False
    [released] = await rows(app_container, workspace_id, Contact, Contact.id == ramesh)
    assert released.counsellor_id is None
    async with admin_db.unscoped() as session:
        viewer_key, _ = await issue_api_key(session, workspace_id, name="viewer", role="viewer")
    assert (
        await client.post("/v1/counsellors", json={"name": "X"}, headers=auth(viewer_key))
    ).status_code == 403


async def test_unmarked_visits_are_listed_and_a_whole_slot_can_be_marked(
    campaign, client, app_container, make_runner, monkeypatch
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    await _hot_lead_books(app_container, make_runner, workspace_id, campaign_id, contacts["Ramesh Nair"])
    [booking] = await rows(app_container, workspace_id, VisitBooking)

    monkeypatch.setattr(app_container, "clock", lambda: AFTER_VISIT)
    assert (await client.get("/v1/visit-bookings-unmarked", headers=h)).json() == {"unmarked": 0}
    # Two days on, the visit is overdue for marking.
    monkeypatch.setattr(app_container, "clock", lambda: AFTER_VISIT + timedelta(days=2))
    assert (await client.get("/v1/visit-bookings-unmarked", headers=h)).json() == {"unmarked": 1}
    overdue = (await client.get("/v1/visit-bookings", params={"unmarked": True}, headers=h)).json()
    assert [b["id"] for b in overdue] == [str(booking.id)]
    funnel = (await client.get(f"/v1/campaigns/{campaign_id}/analytics", headers=h)).json()
    assert funnel["visits"]["unmarked"] == 1 and funnel["completeness"]["attendance"] == 0.0

    marked = await client.post(
        f"/v1/visit-slots/{booking.slot_id}/attendance", json={"status": "attended"}, headers=h
    )
    assert marked.json() == {"marked": 1}
    assert (await client.get("/v1/visit-bookings-unmarked", headers=h)).json() == {"unmarked": 0}
    funnel = (await client.get(f"/v1/campaigns/{campaign_id}/analytics", headers=h)).json()
    assert funnel["completeness"]["attendance"] == 1.0


async def test_a_website_enquiry_goes_straight_into_the_campaign(
    campaign, client, app_container, new_workspace, monkeypatch
):
    workspace_id, key, campaign_id, _ = campaign
    h = auth(key)
    created = await client.post(
        "/v1/lead-sources", json={"campaign_id": campaign_id, "name": "Admissions page form"}, headers=h
    )
    assert created.status_code == 201, created.text
    source = created.json()
    token = source["token"]
    assert token.startswith("rllead_") and source["token_prefix"] == token[:14]
    listed = (await client.get("/v1/lead-sources", headers=h)).json()
    assert [s["token"] for s in listed] == [None]  # the token is shown only once

    lead = {
        "phone": "+91 98100 00099",
        "name": "Kavya Iyer",
        "student_name": "Meera",
        "fields": {"Grade or course of interest": "Grade 3"},
        "whatsapp_opt_in": True,
        "external_id": "form-7781",
    }
    sent = await client.post("/v1/leads", json=lead, headers=auth(token))
    assert sent.status_code == 202, sent.text
    assert sent.json()["status"] == "accepted"
    [intake] = await rows(app_container, workspace_id, LeadIntake)
    [contact] = await rows(app_container, workspace_id, Contact, Contact.id == intake.contact_id)
    assert contact.name == "Kavya Iyer" and contact.enquiry_at == NOW
    [link] = await rows(
        app_container, workspace_id, CampaignContact, CampaignContact.contact_id == contact.id
    )
    assert (str(link.campaign_id), link.status) == (campaign_id, "pending")

    # The form resends: nothing new. A bad token or a bad number is refused.
    again = await client.post("/v1/leads", json=lead, headers=auth(token))
    assert again.json()["id"] == sent.json()["id"]
    assert len(await rows(app_container, workspace_id, LeadIntake)) == 1
    assert (await client.post("/v1/leads", json=lead, headers=auth("rllead_nope"))).status_code == 401
    assert (await client.post("/v1/leads", json=lead, headers=h)).status_code == 401
    junk = await client.post("/v1/leads", json={"phone": "12345678"}, headers=auth(token))
    assert junk.json()["status"] == "rejected"

    # Rotating the token stops the old one at once; a disabled source takes nothing.
    rotated = (
        await client.patch(f"/v1/lead-sources/{source['id']}", json={"rotate_token": True}, headers=h)
    ).json()
    assert rotated["token"] and rotated["token"] != token
    assert (await client.post("/v1/leads", json=lead, headers=auth(token))).status_code == 401
    disabled = await client.patch(f"/v1/lead-sources/{source['id']}", json={"status": "disabled"}, headers=h)
    assert disabled.json()["status"] == "disabled" and disabled.json()["token"] is None
    paused = await client.post("/v1/leads", json={**lead, "external_id": "x"}, headers=auth(rotated["token"]))
    assert paused.status_code == 401
    intakes = (await client.get("/v1/lead-intakes", headers=h)).json()
    assert sorted(i["status"] for i in intakes) == ["accepted", "rejected"]

    # Another workspace cannot see the source.
    _, other_key = await new_workspace("Other School")
    assert (await client.get("/v1/lead-sources", headers=auth(other_key))).json() == []


async def test_a_meta_lead_ad_enquiry_is_read_and_taken_in(
    campaign, client, app_container, settings, monkeypatch
):
    workspace_id, key, campaign_id, _ = campaign
    h = auth(key)
    monkeypatch.setattr(
        app_container,
        "settings",
        settings.model_copy(
            update={
                "meta_leads_app_secret": SecretStr("meta-secret"),
                "meta_leads_verify_token": SecretStr("v"),
            }
        ),
    )
    fetcher = RecordingLeadFetcher(
        {"lead-1": {"full_name": "Nisha Pillai", "phone_number": "+919810000077", "grade": "Grade 1"}}
    )
    monkeypatch.setattr(app_container.leads, "_fetcher", fetcher)
    created = await client.post(
        "/v1/lead-sources",
        json={
            "campaign_id": campaign_id,
            "name": "Facebook admissions ad",
            "kind": "meta_lead_ads",
            "meta_page_id": "1234567",
            "meta_access_token": "EAAG" + "x" * 40,
        },
        headers=h,
    )
    assert created.status_code == 201, created.text

    challenge = await client.get(
        "/v1/webhooks/meta-leads",
        params={"hub.mode": "subscribe", "hub.verify_token": "v", "hub.challenge": "9"},
    )
    assert challenge.text == "9"
    body = json.dumps(
        {
            "object": "page",
            "entry": [
                {
                    "id": "1234567",
                    "changes": [
                        {"field": "leadgen", "value": {"leadgen_id": "lead-1", "page_id": "1234567"}}
                    ],
                }
            ],
        }
    ).encode()
    unsigned = await client.post("/v1/webhooks/meta-leads", content=body)
    assert unsigned.status_code == 401
    signature = "sha256=" + hmac.new(b"meta-secret", body, hashlib.sha256).hexdigest()
    taken = await client.post(
        "/v1/webhooks/meta-leads", content=body, headers={"X-Hub-Signature-256": signature}
    )
    assert taken.json() == {"notices": 1, "taken": 1}, taken.text
    [intake] = await rows(app_container, workspace_id, LeadIntake)
    assert (intake.status, intake.external_id) == ("accepted", "meta:lead-1"), intake.error
    [contact] = await rows(app_container, workspace_id, Contact, Contact.id == intake.contact_id)
    assert contact.name == "Nisha Pillai"


async def test_people_already_known_are_brought_into_a_new_campaign(
    campaign, client, app_container, make_runner
):
    workspace_id, key, campaign_id, contacts = campaign
    h = auth(key)
    await client.post(
        f"/v1/contacts/{contacts['Leela Menon']}/admissions",
        json={"stage": "lost", "occurred_on": "2026-12-07", "lost_reason": "fees"},
        headers=h,
    )
    second = (await client.post("/v1/campaigns", json={"name": "Scholarship drive"}, headers=h)).json()

    empty = await client.post(f"/v1/campaigns/{second['id']}/people", json={}, headers=h)
    assert empty.status_code == 422
    lost_to_fees = {"from_campaign_id": campaign_id, "lost_reasons": ["fees"]}
    preview = await client.post(
        f"/v1/campaigns/{second['id']}/people", params={"dry_run": True}, json=lost_to_fees, headers=h
    )
    assert preview.json() == {"matched": 1, "added": 0}
    added = await client.post(f"/v1/campaigns/{second['id']}/people", json=lost_to_fees, headers=h)
    assert added.json() == {"matched": 1, "added": 1}
    # Running it again adds nobody: they are in the campaign already.
    assert (await client.post(f"/v1/campaigns/{second['id']}/people", json=lost_to_fees, headers=h)).json()[
        "added"
    ] == 0
    no_stage = await client.post(
        f"/v1/campaigns/{second['id']}/people",
        json={"from_campaign_id": campaign_id, "admission_stages": ["none"]},
        headers=h,
    )
    assert no_stage.json()["added"] == 4
    links = await rows(
        app_container, workspace_id, CampaignContact, CampaignContact.campaign_id == uuid.UUID(second["id"])
    )
    assert len(links) == 5 and {link.status for link in links} == {"pending"}
