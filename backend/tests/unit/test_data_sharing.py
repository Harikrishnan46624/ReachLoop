"""The data API's pure checks: webhook URLs, IP allowlists, scopes, cursors and signatures."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest

from reachloop.services.common import ServiceError
from reachloop.services.data_api import ListCursor, parse_ids
from reachloop.services.data_events import EVENT_TYPES, FeedCursor, event_types_for
from reachloop.services.data_keys import SCOPES, check_scopes, ip_allowed, normalize_cidrs
from reachloop.services.webhooks import (
    UnsafeUrl,
    check_event_types,
    check_url,
    signature_header,
    verify_signature,
    vetted_address,
)


@pytest.mark.parametrize(
    "url",
    [
        "http://hooks.example.com/x",  # not HTTPS
        "https://localhost/x",
        "https://api.localhost/x",
        "https://intranet/x",  # a bare name resolves inside the network
        "https://printer.local/x",
        "https://10.0.0.5/x",
        "https://192.168.1.1/x",
        "https://127.0.0.1/x",
        "https://169.254.169.254/latest/meta-data",  # cloud metadata
        "https://[::1]/x",
        "https://[::ffff:10.0.0.1]/x",  # IPv4 hidden in IPv6
        "https://user:pass@hooks.example.com/x",
        "https://hooks.example.com/x#frag",
        "ftp://hooks.example.com/x",
    ],
)
def test_unsafe_webhook_urls_are_refused(url):
    with pytest.raises(UnsafeUrl):
        check_url(url, allow_private=False)


def test_a_public_https_url_is_normalised():
    assert check_url("https://Hooks.Example.com:8443/in?x=1", allow_private=False) == (
        "https://hooks.example.com:8443/in?x=1"
    )
    assert check_url("https://hooks.example.com", allow_private=False) == "https://hooks.example.com/"
    # Development may point at a receiver on this machine.
    assert check_url("http://localhost:9000/hook", allow_private=True) == "http://localhost:9000/hook"


async def test_every_resolved_address_must_be_public():
    async def mixed(host: str, port: int) -> list[str]:
        return ["93.184.216.34", "10.0.0.7"]  # one private answer is enough to refuse

    with pytest.raises(UnsafeUrl):
        await vetted_address("https://hooks.example.com/", allow_private=False, resolver=mixed)

    async def public(host: str, port: int) -> list[str]:
        return ["93.184.216.34"]

    assert await vetted_address("https://hooks.example.com/", allow_private=False, resolver=public) == (
        "93.184.216.34"
    )


def test_ip_allowlists():
    assert normalize_cidrs(["203.0.113.7", " 198.51.100.0/24", "203.0.113.7/32"]) == [
        "203.0.113.7/32",
        "198.51.100.0/24",
    ]
    for bad in (["0.0.0.0/0"], ["::/0"], ["not-an-ip"], ["10.0.0.0/8"] * 0 + ["1.2.3.4/33"]):
        with pytest.raises(ServiceError):
            normalize_cidrs(bad)
    assert ip_allowed("203.0.113.9", []) is True
    assert ip_allowed("198.51.100.20", ["198.51.100.0/24"]) is True
    assert ip_allowed("198.51.101.20", ["198.51.100.0/24"]) is False
    assert ip_allowed(None, ["198.51.100.0/24"]) is False
    assert ip_allowed("garbage", ["198.51.100.0/24"]) is False


def test_scopes_and_the_events_they_open():
    assert check_scopes(["calls:read", "contacts:read", "contacts:read"]) == ["contacts:read", "calls:read"]
    with pytest.raises(ServiceError):
        check_scopes(["transcripts:read"])  # needs calls:read
    with pytest.raises(ServiceError):
        check_scopes([])
    every_scope = set(SCOPES)
    assert set(event_types_for(every_scope)) == set(EVENT_TYPES)
    assert all(t.startswith("visit.") for t in event_types_for({"visits:read"}))
    assert event_types_for({"messages:read"}) == []
    assert check_event_types(["call.completed", "*"]) == ["*"]
    with pytest.raises(ServiceError):
        check_event_types(["call.exploded"])


def test_cursors_round_trip_and_refuse_tampering():
    feed = FeedCursor(txid=12345, id=678)
    assert FeedCursor.decode(feed.encode()) == feed
    page = ListCursor(datetime(2026, 12, 15, 9, 30, tzinfo=UTC), uuid.uuid4())
    assert ListCursor.decode(page.encode()) == page
    for bad in ("", "abc", "eyJ4IjoiYSJ9"):
        with pytest.raises(ServiceError):
            FeedCursor.decode(bad)
        with pytest.raises(ServiceError):
            ListCursor.decode(bad)


def test_ids_filter():
    a, b = uuid.uuid4(), uuid.uuid4()
    assert parse_ids(f"{a}, {b}") == [a, b]
    assert parse_ids(None) is None
    with pytest.raises(ServiceError):
        parse_ids("not-a-uuid")
    with pytest.raises(ServiceError):
        parse_ids(",".join(str(uuid.uuid4()) for _ in range(101)))


def test_signatures_bind_the_body_and_the_time():
    body = b'{"id":"evt_1"}'
    header = signature_header(["whsec_a", "whsec_b"], 1_800_000_000, body)
    assert verify_signature("whsec_a", header, body, now=1_800_000_010)
    assert verify_signature("whsec_b", header, body, now=1_800_000_010)  # during a rotation
    assert not verify_signature("whsec_a", header, body + b" ", now=1_800_000_010)  # altered body
    assert not verify_signature("whsec_a", header, body, now=1_800_000_400)  # replayed later
    assert not verify_signature("whsec_c", header, body, now=1_800_000_010)
    assert not verify_signature("whsec_a", "garbage", body, now=1_800_000_010)


def test_the_published_contract_matches_the_code():
    """DOCS/reference/data-api.openapi.json is what integrators build against: regenerate it with
    `reachloop data-api-spec --out ../DOCS/reference/data-api.openapi.json` when the data API changes."""
    from pathlib import Path

    from reachloop.api.data_spec import render

    published = Path(__file__).resolve().parents[3] / "DOCS" / "reference" / "data-api.openapi.json"
    assert published.read_text(encoding="utf-8") == render()
