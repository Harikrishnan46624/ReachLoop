"""Is the platform's WhatsApp number ready for real follow-ups? (`reachloop whatsapp check`)

Gate 2 needs the platform number working with a system-user token and the follow-up templates
approved. This reads what Meta says about the token, the number, the business account's webhook
subscription, the templates and the Flows, and turns it into one line per check. The judging is
pure, so it is unit-tested; `gather` does the reading.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from reachloop.channels.library import Library as MessageLibrary
from reachloop.channels.whatsapp_cloud import (
    CloudApiWhatsAppSender,
    GraphError,
    ProviderTemplate,
    cloud_language,
)

# The token must send messages and manage templates and Flows on the business account.
REQUIRED_SCOPES = ("whatsapp_business_messaging", "whatsapp_business_management")
TEST_NUMBER_PREFIX = "1555"


class Level(StrEnum):
    OK = "ok"
    WARN = "warn"  # works, but look at it
    WAIT = "wait"  # Meta has not decided yet
    FAIL = "fail"


@dataclass(frozen=True)
class Check:
    area: str
    name: str
    level: Level
    detail: str


@dataclass(frozen=True)
class AccountFacts:
    """What Meta returned, or the error it gave, for each read."""

    token: dict[str, Any] | GraphError
    number: dict[str, Any] | GraphError
    subscriptions: list[dict[str, Any]] | GraphError
    templates: list[ProviderTemplate] | GraphError
    flows: list[dict[str, Any]] | GraphError


async def _attempt(read: Any) -> Any:
    try:
        return await read
    except GraphError as exc:
        return exc
    except Exception as exc:  # a template sync failure is a ChannelError; report it, do not crash
        return GraphError(str(exc) or type(exc).__name__)


async def gather(cloud: CloudApiWhatsAppSender, waba_id: str) -> AccountFacts:
    return AccountFacts(
        token=await _attempt(cloud.describe_token()),
        number=await _attempt(cloud.describe_number()),
        subscriptions=await _attempt(cloud.subscribed_apps(waba_id)),
        templates=await _attempt(cloud.list_templates(waba_id)),
        flows=await _attempt(cloud.list_flows(waba_id)),
    )


def _digits(value: str | None) -> str:
    return re.sub(r"\D", "", value or "")


def token_checks(token: dict[str, Any] | GraphError, waba_id: str) -> list[Check]:
    area = "token"
    if isinstance(token, GraphError):
        return [Check(area, "readable", Level.FAIL, f"Meta refused to describe the token: {token}")]
    checks = []
    if not token.get("is_valid"):
        reason = (token.get("error") or {}).get("message", "Meta says it is not valid")
        return [Check(area, "valid", Level.FAIL, str(reason))]
    checks.append(Check(area, "valid", Level.OK, f"app {token.get('application') or token.get('app_id')}"))

    kind = str(token.get("type", ""))
    if kind == "SYSTEM_USER":
        checks.append(Check(area, "system user", Level.OK, "a system-user token"))
    else:
        checks.append(
            Check(
                area,
                "system user",
                Level.FAIL,
                f"a {kind or 'unknown'} token; create a system user in Business Settings and give it "
                "a token, so it does not end with a person's login",
            )
        )

    expires = int(token.get("expires_at") or 0)
    if expires == 0:
        checks.append(Check(area, "expiry", Level.OK, "never expires"))
    else:
        checks.append(
            Check(
                area,
                "expiry",
                Level.FAIL,
                f"expires at Unix time {expires}; generate it with expiry 'Never'",
            )
        )

    scopes = set(token.get("scopes") or [])
    missing = [s for s in REQUIRED_SCOPES if s not in scopes]
    checks.append(
        Check(area, "permissions", Level.FAIL, f"missing {', '.join(missing)}")
        if missing
        else Check(area, "permissions", Level.OK, ", ".join(REQUIRED_SCOPES))
    )

    # Granular scopes name the business accounts a permission reaches; an empty list means all.
    reaches = {
        str(g.get("scope")): {str(t) for t in g.get("target_ids") or []}
        for g in token.get("granular_scopes") or []
        if isinstance(g, dict)
    }
    blocked = [s for s in REQUIRED_SCOPES if reaches.get(s) and waba_id not in reaches[s]]
    if blocked:
        checks.append(
            Check(
                area,
                "business account",
                Level.FAIL,
                f"{', '.join(blocked)} does not reach business account {waba_id}; "
                "assign the account to the system user",
            )
        )
    else:
        checks.append(Check(area, "business account", Level.OK, f"reaches {waba_id}"))
    return checks


def number_checks(number: dict[str, Any] | GraphError, display_number: str | None) -> list[Check]:
    area = "number"
    if isinstance(number, GraphError):
        return [Check(area, "readable", Level.FAIL, f"Meta refused to describe the number: {number}")]
    shown = number.get("display_phone_number", "?")
    checks = [Check(area, "found", Level.OK, f"{shown}, named {number.get('verified_name', '?')!r}")]

    # Meta's test numbers are +1 555 numbers. They send only to a few registered recipients, so
    # they cannot carry real follow-ups.
    if _digits(str(shown)).startswith(TEST_NUMBER_PREFIX):
        checks.append(
            Check(
                area,
                "real number",
                Level.FAIL,
                "this is Meta's test number, which reaches only registered test recipients; add the "
                "platform's own number to the business account and point the settings at it",
            )
        )

    if display_number and _digits(display_number) != _digits(str(shown)):
        checks.append(
            Check(
                area,
                "display number",
                Level.FAIL,
                f"REACHLOOP_WHATSAPP_DISPLAY_NUMBER is {display_number}, but the number is {shown}",
            )
        )

    status = str(number.get("status", "")).upper()
    if status and status != "CONNECTED":
        checks.append(Check(area, "registered", Level.FAIL, f"status {status}; register it on the Cloud API"))
    else:
        checks.append(Check(area, "registered", Level.OK, "connected"))

    verification = str(number.get("code_verification_status", "")).upper()
    if verification and verification != "VERIFIED":
        checks.append(Check(area, "verified", Level.FAIL, f"code verification {verification}"))

    name = str(number.get("name_status", "")).upper()
    if name in ("APPROVED", "AVAILABLE_WITHOUT_REVIEW"):
        checks.append(Check(area, "display name", Level.OK, name.lower()))
    elif name in ("PENDING_REVIEW", "NONE", ""):
        checks.append(Check(area, "display name", Level.WAIT, f"display name {name.lower() or 'not set'}"))
    else:
        checks.append(Check(area, "display name", Level.FAIL, f"display name {name.lower()}"))

    quality = str(number.get("quality_rating", "")).upper()
    if quality == "RED":
        checks.append(Check(area, "quality", Level.FAIL, "quality RED: Meta may limit or block sends"))
    elif quality == "YELLOW":
        checks.append(Check(area, "quality", Level.WARN, "quality YELLOW"))
    elif quality:
        checks.append(Check(area, "quality", Level.OK, quality.lower()))
    return checks


def webhook_checks(
    subscriptions: list[dict[str, Any]] | GraphError, *, app_secret: bool, verify_token: bool
) -> list[Check]:
    area = "webhook"
    checks = []
    if isinstance(subscriptions, GraphError):
        checks.append(Check(area, "subscribed", Level.FAIL, f"could not read subscriptions: {subscriptions}"))
    elif subscriptions:
        names = ", ".join(str(_app(s).get("name") or _app(s).get("id") or "an app") for s in subscriptions)
        checks.append(Check(area, "subscribed", Level.OK, names))
    else:
        checks.append(
            Check(
                area,
                "subscribed",
                Level.FAIL,
                "no app receives this account's webhooks; POST /{waba-id}/subscribed_apps",
            )
        )
    for setting, present in (
        ("REACHLOOP_WHATSAPP_APP_SECRET", app_secret),
        ("REACHLOOP_WHATSAPP_VERIFY_TOKEN", verify_token),
    ):
        if not present:
            checks.append(Check(area, setting.lower(), Level.FAIL, f"{setting} is not set"))
    return checks


def _app(subscription: dict[str, Any]) -> dict[str, Any]:
    app = subscription.get("whatsapp_business_api_data")
    return app if isinstance(app, dict) else subscription


def template_checks(templates: list[ProviderTemplate] | GraphError, library: MessageLibrary) -> list[Check]:
    area = "template"
    if isinstance(templates, GraphError):
        return [Check(area, "readable", Level.FAIL, f"could not list templates: {templates}")]
    found = {(t.name, t.language): t for t in templates}
    checks = []
    for template in library.templates:
        language = cloud_language(template.language.value)
        name = f"{template.name} ({language})"
        provider = found.get((template.name, language))
        if provider is None:
            checks.append(
                Check(
                    area,
                    name,
                    Level.FAIL,
                    f"not submitted; run `reachloop whatsapp submit-templates --only {template.name}`",
                )
            )
        elif provider.status == "approved":
            ours = template.category.value
            if provider.category and provider.category != ours:
                checks.append(
                    Check(
                        area,
                        name,
                        Level.WARN,
                        f"approved, but Meta filed it as {provider.category}, not {ours}: "
                        "the price per message changes",
                    )
                )
            else:
                checks.append(Check(area, name, Level.OK, "approved"))
        elif provider.status == "pending":
            checks.append(Check(area, name, Level.WAIT, "waiting for Meta's review"))
        elif provider.status == "rejected":
            reason = provider.rejected_reason or "no reason given"
            checks.append(Check(area, name, Level.FAIL, f"rejected: {reason}"))
        else:
            checks.append(Check(area, name, Level.FAIL, f"{provider.status}: Meta stopped its use"))
    return checks


def flow_checks(
    flows: list[dict[str, Any]] | GraphError, library: MessageLibrary, *, enabled: bool
) -> list[Check]:
    """Flows are optional: without them the conversation asks with buttons and lists instead."""
    area = "flow"
    if isinstance(flows, GraphError):
        level = Level.FAIL if enabled else Level.WARN
        return [Check(area, "readable", level, f"could not list Flows: {flows}")]
    status = {str(f.get("name")): str(f.get("status", "")).upper() for f in flows}
    checks = []
    for flow in library.flows:
        state = status.get(flow.name)
        if state == "PUBLISHED":
            checks.append(Check(area, flow.name, Level.OK, "published"))
            continue
        detail = f"{(state or 'missing').lower()}; run `reachloop whatsapp publish-flows`"
        if enabled:
            checks.append(Check(area, flow.name, Level.FAIL, detail + " (REACHLOOP_WHATSAPP_FLOWS is on)"))
        else:
            checks.append(Check(area, flow.name, Level.WARN, detail + " (optional while Flows are off)"))
    return checks


def readiness(
    facts: AccountFacts,
    library: MessageLibrary,
    *,
    waba_id: str,
    display_number: str | None,
    app_secret: bool,
    verify_token: bool,
    flows_enabled: bool,
) -> list[Check]:
    return [
        *token_checks(facts.token, waba_id),
        *number_checks(facts.number, display_number),
        *webhook_checks(facts.subscriptions, app_secret=app_secret, verify_token=verify_token),
        *template_checks(facts.templates, library),
        *flow_checks(facts.flows, library, enabled=flows_enabled),
    ]


def ready(checks: Iterable[Check]) -> bool:
    """Ready means nothing failed and Meta has decided everything: warnings are allowed."""
    return all(c.level in (Level.OK, Level.WARN) for c in checks)


def report(checks: Sequence[Check]) -> str:
    width = max((len(f"{c.area} {c.name}") for c in checks), default=0)
    lines = [f"{c.level.value.upper():<4}  {f'{c.area} {c.name}':<{width}}  {c.detail}" for c in checks]
    counts = {level: sum(1 for c in checks if c.level is level) for level in Level}
    verdict = "READY" if ready(checks) else "NOT READY"
    summary = ", ".join(f"{n} {level.value}" for level, n in counts.items() if n)
    return "\n".join([*lines, "", f"{verdict}: {summary}"])
