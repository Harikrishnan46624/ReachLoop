"""Copy call transcripts written as JSON files in object storage into the call_transcripts table.

Before revision 9d3f5b1e7a28 the agent's transcript was a file at
<workspace>/calls/<attempt>/transcript.json, encrypted under its object key. This reads each such
file, checks it, and adds the call's row, encrypted for the table. A call that already has a row,
or that is no longer in the database, is skipped, so running it again is harmless. The files are
left where they are; delete them once the import is checked.
"""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.exceptions import InvalidTag

from reachloop.db.models import CallAttempt
from reachloop.db.session import Database
from reachloop.domain.calls.transcript import Transcript
from reachloop.services.calls import has_transcript, transcript_row
from reachloop.services.common import KeyRing, ServiceError, object_context
from reachloop.storage.objects import ObjectStore


@dataclass
class ImportReport:
    imported: int = 0
    already_in_database: int = 0
    call_not_found: int = 0
    failed: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class TranscriptFile:
    workspace_id: uuid.UUID
    attempt_id: uuid.UUID

    @property
    def key(self) -> str:
        return f"{self.workspace_id}/calls/{self.attempt_id}/transcript.json"


def transcript_files(root: Path) -> Iterator[TranscriptFile]:
    """Every <workspace>/calls/<attempt>/transcript.json under root, ordered by workspace."""
    for path in sorted(root.glob("*/calls/*/transcript.json")):
        try:
            yield TranscriptFile(uuid.UUID(path.parts[-4]), uuid.UUID(path.parts[-2]))
        except ValueError:
            continue  # not a folder this application wrote


async def import_transcripts(
    db: Database, keyring: KeyRing, store: ObjectStore, root: Path, *, dry_run: bool = False
) -> ImportReport:
    report = ImportReport()
    for workspace_id, group in itertools.groupby(transcript_files(root), lambda f: f.workspace_id):
        files = list(group)
        async with db.tenant(workspace_id) as session:
            try:
                cipher = await keyring.cipher(session, workspace_id)
            except ServiceError:  # the workspace was deleted
                report.call_not_found += len(files)
                continue
            for file in files:
                if await has_transcript(session, file.attempt_id):
                    report.already_in_database += 1
                    continue
                if await session.get(CallAttempt, file.attempt_id) is None:
                    report.call_not_found += 1
                    continue
                try:
                    data = cipher.decrypt(await store.get(file.key), object_context(file.key))
                    transcript = Transcript.model_validate_json(data)
                except (InvalidTag, ValueError, OSError) as exc:  # ValidationError is a ValueError
                    report.failed.append(f"{file.key}: {type(exc).__name__}")
                    continue
                if transcript.call_attempt_id != file.attempt_id:
                    report.failed.append(f"{file.key}: belongs to call {transcript.call_attempt_id}")
                    continue
                if not dry_run:
                    session.add(transcript_row(cipher, workspace_id, transcript))
                report.imported += 1
    return report
