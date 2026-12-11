"""Call transcripts live in the call_transcripts table: encrypted content, times and counts in clear."""

from __future__ import annotations

import uuid

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import ProgrammingError

from reachloop.db.models import CallAttempt, CallTranscript, JourneyJob
from reachloop.services.calls import transcript_context
from reachloop.services.common import object_context
from reachloop.services.transcript_import import TranscriptFile, import_transcripts
from reachloop.storage.objects import LocalObjectStore
from tests.factories import NOW, make_transcript
from tests.integration.test_post_call_loop import connected, dial, ready_campaign, report, rows

pytestmark = pytest.mark.integration


async def test_a_transcript_is_one_encrypted_row_with_its_counts_in_clear(
    client, admin_db, app_container, new_workspace
):
    workspace_id, _, campaign_id, contacts = await ready_campaign(client, admin_db, new_workspace)
    attempt_id = await dial(app_container, workspace_id, campaign_id, contacts["Ramesh Nair"], NOW)
    await report(app_container, workspace_id, attempt_id, connected(attempt_id), NOW)
    # The result queued the call's analysis. The worker in other tests leases jobs from every
    # workspace, so take it away rather than leave it for them.
    async with admin_db.tenant(workspace_id) as session:
        await session.execute(delete(JourneyJob).where(JourneyJob.workspace_id == workspace_id))

    [stored] = await rows(app_container, workspace_id, CallTranscript)
    expected = make_transcript(attempt_id)
    assert (stored.call_attempt_id, stored.schema_version, stored.opening_language) == (
        attempt_id,
        1,
        "en-IN",
    )
    assert (stored.started_at, stored.ended_at, stored.end_reason) == (
        expected.started_at,
        expected.ended_at,
        "agent_end_call",
    )
    assert (stored.turn_count, stored.caller_words, stored.tool_call_count) == (
        6,
        expected.caller_words(),
        2,
    )
    assert stored.tools_used == ["book_visit", "list_visit_slots"]
    assert stored.size_bytes == len(expected.model_dump_json().encode())

    # What the person said is never in clear, and the ciphertext only opens for its own call.
    assert b"Ramesh" not in stored.content_ciphertext and b"Saturday" not in stored.content_ciphertext
    async with app_container.db.tenant(workspace_id) as session:
        cipher = await app_container.keyring.cipher(session, workspace_id)
        attempt = await session.get(CallAttempt, attempt_id)
        assert await app_container.calls.load_transcript(session, attempt) == expected
    with pytest.raises(InvalidTag):
        cipher.decrypt(stored.content_ciphertext, transcript_context(uuid.uuid4()))
    assert not any(app_container.settings.object_dir.glob("*/calls/*"))  # no files any more

    # The application adds transcripts and never edits or deletes them.
    for statement in (update(CallTranscript).values(turn_count=0), delete(CallTranscript)):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with app_container.db.tenant(workspace_id) as session:
                await session.execute(statement)

    # Another workspace sees none of them.
    other_id, _ = await new_workspace("Other School")
    async with app_container.db.tenant(other_id) as session:
        assert await session.scalar(select(func.count()).select_from(CallTranscript)) == 0


async def test_transcript_files_from_before_the_table_are_imported_once(
    client, admin_db, app_container, new_workspace, tmp_path
):
    workspace_id, _, campaign_id, contacts = await ready_campaign(client, admin_db, new_workspace)
    attempt_id = await dial(app_container, workspace_id, campaign_id, contacts["Leela Menon"], NOW)
    store = LocalObjectStore(tmp_path)
    async with app_container.db.tenant(workspace_id) as session:
        cipher = await app_container.keyring.cipher(session, workspace_id)

    async def legacy(file: TranscriptFile, data: bytes) -> None:
        """Written as the agent wrote transcripts before the table: encrypted under the object key."""
        await store.put(file.key, cipher.encrypt(data, object_context(file.key)))

    transcript = make_transcript(attempt_id)
    await legacy(TranscriptFile(workspace_id, attempt_id), transcript.model_dump_json().encode())
    gone = uuid.uuid4()
    await legacy(TranscriptFile(workspace_id, gone), make_transcript(gone).model_dump_json().encode())
    # A real call whose file holds another call's transcript, and one whose file is not a transcript.
    other = await dial(app_container, workspace_id, campaign_id, contacts["Suresh Kumar"], NOW)
    await legacy(TranscriptFile(workspace_id, other), transcript.model_dump_json().encode())
    broken = await dial(app_container, workspace_id, campaign_id, contacts["Joseph Thomas"], NOW)
    await legacy(TranscriptFile(workspace_id, broken), b"{}")

    first = await import_transcripts(app_container.db, app_container.keyring, store, tmp_path)
    assert (first.imported, first.already_in_database, first.call_not_found) == (1, 0, 1)
    assert sorted(first.failed) == sorted(
        [
            f"{TranscriptFile(workspace_id, other).key}: belongs to call {attempt_id}",
            f"{TranscriptFile(workspace_id, broken).key}: ValidationError",
        ]
    )
    async with app_container.db.tenant(workspace_id) as session:
        attempt = await session.get(CallAttempt, attempt_id)
        assert await app_container.calls.load_transcript(session, attempt) == transcript

    again = await import_transcripts(app_container.db, app_container.keyring, store, tmp_path)
    assert (again.imported, again.already_in_database) == (0, 1)
    assert len(await rows(app_container, workspace_id, CallTranscript)) == 1
