"""Meta lead ads: the "leadgen" webhook, and fetching the lead it announces.

Meta posts only the lead's id (and its page and form); the answers are read from the Graph API
with the page's access token: GET /{leadgen_id}?fields=created_time,field_data. Each answer comes
as {"name": ..., "values": [...]}, named by the form's question: full_name, phone_number, email,
or a custom question's own key.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

logger = logging.getLogger("reachloop.meta_leads")


@dataclass(frozen=True)
class LeadNotice:
    leadgen_id: str
    page_id: str
    form_id: str | None


def parse_notices(payload: Any) -> list[LeadNotice]:
    """The leads a webhook announces; anything else in it is ignored."""
    notices: list[LeadNotice] = []
    if not isinstance(payload, dict) or payload.get("object") != "page":
        return notices
    for entry in payload.get("entry") or []:
        if not isinstance(entry, dict):
            continue
        for change in entry.get("changes") or []:
            if not isinstance(change, dict) or change.get("field") != "leadgen":
                continue
            value = change.get("value") or {}
            leadgen_id, page_id = value.get("leadgen_id"), value.get("page_id") or entry.get("id")
            if isinstance(leadgen_id, str | int) and isinstance(page_id, str | int):
                form = value.get("form_id")
                notices.append(
                    LeadNotice(str(leadgen_id)[:100], str(page_id)[:40], str(form)[:40] if form else None)
                )
    return notices


class MetaLeadError(Exception):
    pass


class LeadFetcher(Protocol):
    async def fetch(self, leadgen_id: str, access_token: str) -> dict[str, str]:
        """The lead's answers, question key -> first value. Raises MetaLeadError."""
        ...


def answers(lead: Any) -> dict[str, str]:
    found: dict[str, str] = {}
    for item in (lead or {}).get("field_data") or []:
        if not isinstance(item, dict):
            continue
        name, values = item.get("name"), item.get("values")
        if isinstance(name, str) and isinstance(values, list) and values:
            found[name[:100]] = str(values[0])[:500]
    return found


class GraphLeadFetcher:
    def __init__(self, graph_url: str, version: str, timeout: float = 10.0) -> None:
        self._base = f"{graph_url.rstrip('/')}/{version}"
        self._client = httpx.AsyncClient(timeout=timeout)

    async def fetch(self, leadgen_id: str, access_token: str) -> dict[str, str]:
        try:
            response = await self._client.get(
                f"{self._base}/{leadgen_id}",
                params={"fields": "created_time,field_data"},
                headers={"Authorization": f"Bearer {access_token}"},
            )
        except httpx.HTTPError as exc:
            raise MetaLeadError(f"Graph API unreachable: {type(exc).__name__}") from exc
        if response.status_code != 200:
            raise MetaLeadError(f"Graph API answered {response.status_code}")
        return answers(response.json())

    async def aclose(self) -> None:
        await self._client.aclose()


@dataclass
class RecordingLeadFetcher:
    """Development and test stand-in: answers from a dict keyed by leadgen id."""

    leads: dict[str, dict[str, str]]

    async def fetch(self, leadgen_id: str, access_token: str) -> dict[str, str]:
        if leadgen_id not in self.leads:
            raise MetaLeadError("lead not found")
        return dict(self.leads[leadgen_id])
