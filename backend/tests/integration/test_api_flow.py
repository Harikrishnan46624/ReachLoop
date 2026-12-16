"""End to end through the HTTP API: template -> campaign -> import -> eligibility -> publish -> opt-out."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from reachloop.db.models import AuditEvent, CampaignContact, ConsentRecord, Contact, DndEntry, KnowledgeSet
from reachloop.security.crypto import keyed_hash
from reachloop.services.workspaces import issue_api_key
from tests.integration.conftest import auth

pytestmark = pytest.mark.integration

# The product document's Step 1 columns. The clock is fixed at Tue 8 Dec 2026, 11:00 IST.
CSV = """Parent or guardian name,Mobile number,Student name,Grade or course of interest,Enquiry source,Enquiry date,Preferred language,Area,Notes
Ramesh Nair,+91 98765 43210,Ananya,Grade 6,Website form,06/12/2026,Malayalam,Kakkanad,Sibling already studying here
Leela Menon,12345,Arjun,Grade 2,Education fair,06/12/2026,English,Edappally,
Ramesh Nair,09876543210,Ananya,Grade 6,Walk-in,06/12/2026,Malayalam,Kakkanad,
Suresh Kumar,9876543212,Diya,LKG,Website form,07/12/2026,Hindi,Aluva,
Fathima Rahim,9876543213,Ayaan,Grade 9,Facebook ad,05/12/2026,,Kaloor,
Joseph Thomas,9876543214,Maria,B.Com,Website form,20/11/2026,English,Vyttila,
"""


async def test_access_needs_a_valid_key_and_a_suitable_role(client, new_workspace, admin_db):
    workspace_id, _ = await new_workspace()
    assert (await client.get("/v1/campaigns")).status_code == 401
    assert (await client.get("/v1/campaigns", headers=auth("rl_bad_key"))).status_code == 401
    async with admin_db.unscoped() as session:
        viewer_key, _ = await issue_api_key(session, workspace_id, name="viewer", role="viewer")
    assert (await client.get("/v1/campaigns", headers=auth(viewer_key))).status_code == 200
    denied = await client.post("/v1/campaigns", json={"name": "x"}, headers=auth(viewer_key))
    assert denied.status_code == 403


async def test_admissions_campaign_end_to_end(client, new_workspace, admin_db, app_container, settings):
    workspace_id, key = await new_workspace()
    h = auth(key)
    hash_key = settings.phone_hash_key_bytes

    # Platform DND says Suresh blocked education calls; Fathima opted out earlier.
    async with admin_db.unscoped() as session:
        await session.execute(
            insert(DndEntry)
            .values(phone_hash=keyed_hash("+919876543212", hash_key), categories=["education"], source="test")
            .on_conflict_do_nothing()
        )
    opt_out = await client.post(
        "/v1/opt-outs", json={"phone": "98765 43213", "source": "whatsapp"}, headers=h
    )
    assert opt_out.status_code == 201

    # 1. Campaign from the Admissions template.
    templates = (await client.get("/v1/templates", headers=h)).json()
    assert [t["key"] for t in templates] == ["admissions", "reactivation"]
    created = await client.post("/v1/campaigns", json={"name": "2027-28 intake"}, headers=h)
    assert created.status_code == 201, created.text
    campaign = created.json()
    assert (campaign["status"], campaign["draft_revision"], campaign["campaign_type"]) == (
        "draft",
        1,
        "promotional",
    )

    # 2. Upload: the product document's columns map without help.
    upload = await client.post(
        "/v1/contact-imports",
        data={"campaign_id": campaign["id"]},
        files={"file": ("enquiries.csv", CSV.encode(), "text/csv")},
        headers=h,
    )
    assert upload.status_code == 201, upload.text
    uploaded = upload.json()
    assert uploaded["row_count"] == 6
    mapping = uploaded["suggested_mapping"]
    assert mapping["phone"] == "Mobile number" and mapping["student_dob"] is None
    assert {f["key"] for f in uploaded["fields"] if f["required"]} == {"phone", "student_name"}

    # 3. Commit.
    commit = await client.post(
        f"/v1/contact-imports/{uploaded['id']}/commit", json={"mapping": mapping}, headers=h
    )
    assert commit.status_code == 200, commit.text
    report = commit.json()["report"]
    assert {
        k: report[k]
        for k in (
            "rows",
            "rejected",
            "duplicates_in_file",
            "created",
            "skipped_opted_out",
            "dnd_registered",
            "added_to_campaign",
            "minors",
            "enquiries_older_than_7_days",
        )
    } == {
        "rows": 6,
        "rejected": 1,
        "duplicates_in_file": 1,
        "created": 3,
        "skipped_opted_out": 1,
        "dnd_registered": 1,
        "added_to_campaign": 3,
        "minors": 3,
        "enquiries_older_than_7_days": 1,
    }
    assert {(i["row"], i["code"]) for i in report["issues"]} == {
        (3, "phone_invalid"),
        (4, "duplicate_in_file"),
        (7, "enquiry_older_than_7_days"),
    }
    # Retrying the same commit is harmless; a different mapping is refused.
    again = await client.post(
        f"/v1/contact-imports/{uploaded['id']}/commit", json={"mapping": mapping}, headers=h
    )
    assert again.status_code == 200 and again.json()["report"] == report
    other = await client.post(
        f"/v1/contact-imports/{uploaded['id']}/commit",
        json={"mapping": {**mapping, "notes": None}},
        headers=h,
    )
    assert other.status_code == 409

    # Phone numbers are stored encrypted, and each enquiry is kept as consent proof.
    # (The admin connection is a superuser and bypasses row-level security, so filter explicitly.)
    async with admin_db.tenant(workspace_id) as session:
        contacts = list(
            await session.scalars(
                select(Contact).where(Contact.workspace_id == workspace_id).order_by(Contact.name)
            )
        )
        consents = list(
            await session.scalars(select(ConsentRecord).where(ConsentRecord.workspace_id == workspace_id))
        )
        cipher = await app_container.keyring.cipher(session, workspace_id)
    assert [c.name for c in contacts] == ["Joseph Thomas", "Ramesh Nair", "Suresh Kumar"]
    ramesh = contacts[1]
    assert b"9876543210" not in ramesh.phone_ciphertext
    assert cipher.decrypt_text(ramesh.phone_ciphertext, "contact.phone") == "+919876543210"
    assert ramesh.language == "ml-IN" and ramesh.subject_is_minor
    assert ramesh.fields["notes"] == "Sibling already studying here"
    assert len(consents) == 3 and all(c.proof_ref.startswith("contact_import:") for c in consents)

    # 4. Before publishing nothing can be dialled, and the preview says why.
    preview = (await client.get(f"/v1/campaigns/{campaign['id']}/eligibility", headers=h)).json()
    assert (preview["spec_source"], preview["open_contacts"], preview["callable_now"]) == ("draft", 3, 0)
    assert preview["blocks"]["caller_id_not_declared"] == 3
    assert preview["blocks"]["dnd_registered"] == 1
    assert preview["blocks"]["enquiry_period_expired"] == 1

    # 5. Publishing fails closed until every readiness check passes.
    blocked = await client.post(f"/v1/campaigns/{campaign['id']}/versions/1/publish", headers=h)
    assert blocked.status_code == 422
    assert {d["code"] for d in blocked.json()["error"]["details"]} == {
        "institution_name_missing",
        "a2p_not_declared",
        "caller_id_missing",
        "knowledge_missing",
        "whatsapp_template_not_approved",
    }

    assert (
        await client.patch("/v1/workspace", json={"a2p_declaration_ref": "A2P-2026-0042"}, headers=h)
    ).status_code == 200
    caller = await client.post(
        "/v1/caller-ids",
        json={
            "number": "140 123 4567",
            "series": "140",
            "trunk_ref": "trunk-a",
            "declaration_ref": "DECL-7",
            "declared_at": "2026-12-01T10:00:00+05:30",
        },
        headers=h,
    )
    assert caller.status_code == 201, caller.text
    assert caller.json()["number_e164"] == "+911401234567"
    bad_caller = await client.post(
        "/v1/caller-ids", json={"number": "9876543210", "series": "140"}, headers=h
    )
    assert bad_caller.status_code == 422
    for template in (
        "visit_confirmation",
        "visit_reminder",
        "brochure_and_fees",
        "thank_you",
        "call_me_back",
        "visit_today",
        "visit_missed",
    ):
        category = "utility" if template.startswith("visit") else "marketing"
        put = await client.put(
            f"/v1/whatsapp-templates/{template}/en-IN",
            json={"category": category, "status": "approved"},
            headers=h,
        )
        assert put.status_code == 200
    async with admin_db.tenant(workspace_id) as session:
        knowledge = KnowledgeSet(
            workspace_id=workspace_id, name="Fees and programmes 2027-28", status="approved"
        )
        session.add(knowledge)
    stale = await client.patch(
        f"/v1/campaigns/{campaign['id']}/draft",
        json={"revision": 0, "changes": {"institution_name": "x"}},
        headers=h,
    )
    assert stale.status_code == 409
    bad_spec = await client.patch(
        f"/v1/campaigns/{campaign['id']}/draft",
        json={"revision": 1, "changes": {"tools": ["end_call"]}},
        headers=h,
    )
    assert bad_spec.status_code == 422
    edited = await client.patch(
        f"/v1/campaigns/{campaign['id']}/draft",
        json={
            "revision": 1,
            "changes": {
                "institution_name": "Greenfield Academy",
                "caller_id_ids": [caller.json()["id"]],
                "knowledge": {"knowledge_set_id": str(knowledge.id)},
            },
        },
        headers=h,
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["draft_revision"] == 2

    published = await client.post(f"/v1/campaigns/{campaign['id']}/versions/1/publish", headers=h)
    assert published.status_code == 201, published.text
    version = published.json()
    assert version["version"] == 1 and len(version["spec_sha256"]) == 64
    assert version["spec"]["institution_name"] == "Greenfield Academy"
    assert (
        await client.post(f"/v1/campaigns/{campaign['id']}/versions/1/publish", headers=h)
    ).status_code == 409
    assert (await client.get(f"/v1/campaigns/{campaign['id']}", headers=h)).json()["status"] == "published"

    # 6. Now Ramesh can be called; Suresh (DND) and Joseph (enquiry over 7 days) never can.
    preview = (await client.get(f"/v1/campaigns/{campaign['id']}/eligibility", headers=h)).json()
    assert preview["spec_source"] == "version 1"
    assert (preview["callable_now"], preview["permanently_blocked"], preview["waiting"]) == (1, 2, 0)

    # 7. Ramesh opts out on a call: he leaves the campaign at once, and repeating it is harmless.
    first = await client.post("/v1/opt-outs", json={"phone": "+919876543210", "source": "call"}, headers=h)
    second = await client.post("/v1/opt-outs", json={"phone": "9876543210", "source": "api"}, headers=h)
    assert (first.status_code, second.status_code) == (201, 200)
    assert second.json()["id"] == first.json()["id"]
    preview = (await client.get(f"/v1/campaigns/{campaign['id']}/eligibility", headers=h)).json()
    assert (preview["open_contacts"], preview["callable_now"]) == (2, 0)
    async with admin_db.tenant(workspace_id) as session:
        statuses = set(
            await session.scalars(
                select(CampaignContact.final_outcome).where(CampaignContact.workspace_id == workspace_id)
            )
        )
        actions = list(
            await session.scalars(
                select(AuditEvent.action)
                .where(AuditEvent.workspace_id == workspace_id)
                .order_by(AuditEvent.id)
            )
        )
    assert "do_not_call" in statuses

    # Every step left an audit trail, without phone numbers in it.
    assert actions == [
        "workspace.created",
        "api_key.issued",
        "opt_out.recorded",
        "campaign.created",
        "contact_import.uploaded",
        "contact_import.committed",
        "workspace.a2p_declaration_set",
        "caller_id.registered",
        *["whatsapp_template.status_set"] * 7,
        "campaign.draft_updated",
        "campaign.published",
        "opt_out.recorded",
    ]


async def test_a_list_of_student_names_and_numbers_is_enough(client, new_workspace, admin_db):
    """No parent name, grade, source or date: the stated date becomes enquiry proof, marked as stated."""
    workspace_id, key = await new_workspace()
    h = auth(key)
    campaign = (await client.post("/v1/campaigns", json={"name": "Walk-ins"}, headers=h)).json()
    csv = "Name,Mobile\nAnanya,9876543220\nArjun,9876543221\n"

    async def upload() -> dict:
        response = await client.post(
            "/v1/contact-imports",
            data={"campaign_id": campaign["id"]},
            files={"file": ("walk-ins.csv", csv.encode(), "text/csv")},
            headers=h,
        )
        assert response.status_code == 201, response.text
        return response.json()

    first = await upload()
    mapping = first["suggested_mapping"]
    assert (mapping["student_name"], mapping["phone"], mapping["contact_name"]) == ("Name", "Mobile", None)
    future = await client.post(
        f"/v1/contact-imports/{first['id']}/commit",
        json={"mapping": mapping, "stated_enquiry_date": "2026-12-20"},
        headers=h,
    )
    assert future.status_code == 422
    assert future.json()["error"]["code"] == "enquiry_date_in_future"

    commit = await client.post(
        f"/v1/contact-imports/{first['id']}/commit",
        json={"mapping": mapping, "stated_enquiry_date": "2026-12-07"},
        headers=h,
    )
    assert commit.status_code == 200, commit.text
    report = commit.json()["report"]
    assert (report["rejected"], report["added_to_campaign"]) == (0, 2)
    assert (report["enquiry_date_stated"], report["no_enquiry_date"]) == (2, 0)
    assert report["stated_enquiry_date"] == "2026-12-07"
    assert report["issues"] == []
    # The stated date is part of the request: a retry with another date is refused.
    retry = await client.post(
        f"/v1/contact-imports/{first['id']}/commit",
        json={"mapping": mapping, "stated_enquiry_date": "2026-12-06"},
        headers=h,
    )
    assert retry.status_code == 409

    async with admin_db.tenant(workspace_id) as session:
        contacts = list(await session.scalars(select(Contact).where(Contact.workspace_id == workspace_id)))
        consents = list(
            await session.scalars(select(ConsentRecord).where(ConsentRecord.workspace_id == workspace_id))
        )
    assert {c.name for c in contacts} == {None}
    assert {c.fields["student_name"] for c in contacts} == {"Ananya", "Arjun"}
    assert len(consents) == 2
    assert all(c.proof_ref.endswith(":enquiry_date_stated_at_import") for c in consents)

    # Without a stated date the contacts are added, but there is no enquiry to call them on.
    csv = "Student name,Mobile\nDiya,9876543222\n"
    second = await upload()
    commit = await client.post(
        f"/v1/contact-imports/{second['id']}/commit", json={"mapping": second["suggested_mapping"]}, headers=h
    )
    assert commit.status_code == 200, commit.text
    report = commit.json()["report"]
    assert (report["added_to_campaign"], report["no_enquiry_date"], report["stated_enquiry_date"]) == (
        1,
        1,
        None,
    )
    preview = (await client.get(f"/v1/campaigns/{campaign['id']}/eligibility", headers=h)).json()
    assert preview["open_contacts"] == 3
    assert preview["blocks"]["no_consent_or_enquiry"] == 1

    # Each upload adds to the campaign; the list shows both, newest first, and the total.
    listed = await client.get(f"/v1/campaigns/{campaign['id']}/contact-imports", headers=h)
    assert listed.status_code == 200, listed.text
    body = listed.json()
    assert body["total_contacts"] == 3
    assert [(i["id"], i["status"], i["added_to_campaign"]) for i in body["imports"]] == [
        (second["id"], "committed", 1),
        (first["id"], "committed", 2),
    ]
    assert "report" not in body["imports"][0]


async def test_contacts_typed_in_the_console_are_added(client, new_workspace):
    """The console sends typed contacts as a CSV with a column per field, labels as headers,
    empty cells for what was not typed, and maps every field to its own column."""
    _, key = await new_workspace()
    h = auth(key)
    campaign = (await client.post("/v1/campaigns", json={"name": "Phone enquiries"}, headers=h)).json()
    fields = campaign["draft_spec"]["contact_fields"]
    values = {
        "student_name": "Meera",
        "phone": "9876543230",
        "enquiry_date": "2026-12-07",
        "whatsapp_opt_in": "yes",
    }
    header = ",".join(f["label"] for f in fields)
    row = ",".join(values.get(f["key"], "") for f in fields)
    upload = await client.post(
        "/v1/contact-imports",
        data={"campaign_id": campaign["id"]},
        files={"file": ("typed-in-2026-12-08.csv", f"{header}\r\n{row}\r\n".encode(), "text/csv")},
        headers=h,
    )
    assert upload.status_code == 201, upload.text
    commit = await client.post(
        f"/v1/contact-imports/{upload.json()['id']}/commit",
        json={"mapping": {f["key"]: f["label"] for f in fields}, "keep_unmapped_columns": False},
        headers=h,
    )
    assert commit.status_code == 200, commit.text
    report = commit.json()["report"]
    assert (report["added_to_campaign"], report["rejected"], report["whatsapp_opt_ins"]) == (1, 0, 1)
    assert report["no_enquiry_date"] == 0


async def test_workspaces_cannot_reach_each_other(client, new_workspace):
    _, key_a = await new_workspace("School A")
    _, key_b = await new_workspace("School B")
    campaign = (await client.post("/v1/campaigns", json={"name": "A's intake"}, headers=auth(key_a))).json()
    assert (await client.get(f"/v1/campaigns/{campaign['id']}", headers=auth(key_b))).status_code == 404
    assert (await client.get("/v1/campaigns", headers=auth(key_b))).json() == []
    upload = await client.post(
        "/v1/contact-imports",
        data={"campaign_id": campaign["id"]},
        files={"file": ("list.csv", CSV.encode(), "text/csv")},
        headers=auth(key_b),
    )
    assert upload.status_code == 404
    listed = await client.get(f"/v1/campaigns/{campaign['id']}/contact-imports", headers=auth(key_b))
    assert listed.status_code == 404


async def test_upload_rejects_bad_files(client, new_workspace):
    _, key = await new_workspace()
    campaign = (await client.post("/v1/campaigns", json={"name": "c"}, headers=auth(key))).json()
    response = await client.post(
        "/v1/contact-imports",
        data={"campaign_id": campaign["id"]},
        files={"file": ("list.pdf", b"%PDF-1.7", "application/pdf")},
        headers=auth(key),
    )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "file_unsupported_format"
