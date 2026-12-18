"""Admin commands. They connect as the schema owner (REACHLOOP_ADMIN_DATABASE_URL).

python -m reachloop.cli create-workspace --name "Greenfield Academy"
python -m reachloop.cli create-api-key --workspace <id> --role campaign_manager --name "ops laptop"
python -m reachloop.cli create-platform-admin --name "Asha (ops)" [--email a@x.in] [--allow 203.0.113.0/24]
python -m reachloop.cli revoke-platform-admin --id <admin id>
python -m reachloop.cli set-dnd --phone 9876543210 --categories all
python -m reachloop.cli top-up --workspace <id> --amount 5000 --ref "invoice 2026-041"
python -m reachloop.cli costs summary --campaign <id>
python -m reachloop.cli costs journey --campaign <id> --contact <id>
python -m reachloop.cli costs export --level steps --out steps.csv [--workspace <id>] [--campaign <id>]
python -m reachloop.cli whatsapp library
python -m reachloop.cli whatsapp submit-templates [--only visit_reminder] [--dry-run]
python -m reachloop.cli whatsapp publish-flows [--dry-run]
python -m reachloop.cli whatsapp check [--json]
python -m reachloop.cli language-review export --out review.xlsx [--voices samples/]
python -m reachloop.cli language-review check --file review.xlsx
python -m reachloop.cli sarvam-tools [--format json] [--out tools.md]
python -m reachloop.cli test-call --workspace <id> --campaign <id> --to 98XXXXXXXX [--name "Your name"]
python -m reachloop.cli import-transcripts [--dry-run]
python -m reachloop.cli cache ping
python -m reachloop.cli cache stats [--days 7] [--workspace <id>]
python -m reachloop.cli cache purge --workspace <id>
python -m reachloop.cli logs search [--since 24h] [--level warning] [--event "llm.*"] [--contact <id>]
python -m reachloop.cli logs trace <request, call attempt, contact, job or any other id> [--since 30d]
python -m reachloop.cli logs summary [--since 24h] [--workspace <id>]

Credits are added here, by the platform operator after payment, and never through the API: a
workspace's own key must not be able to grant itself credit. Cost to serve is read here too: vendor
prices and margin are the platform's figures, not the workspace's. The WhatsApp message library
is submitted here to the platform number's business account, where every workspace without a
number of its own sends from.
"""

from __future__ import annotations

import argparse
import asyncio
import collections
import csv
import json
import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.channels.library import message_library
from reachloop.config import get_settings
from reachloop.db.models import ROLES, DndEntry, PlatformAdmin, PlatformAuditEvent
from reachloop.db.session import Database
from reachloop.domain.phone import normalize_phone
from reachloop.observability import log_query
from reachloop.observability.db_logs import asyncpg_dsn
from reachloop.runtime import build_whatsapp_cloud
from reachloop.security.crypto import LocalKeyWrapper, keyed_hash
from reachloop.services import cost_analysis, language_review, platform, whatsapp_readiness
from reachloop.services.billing import PAISA, balance, top_up
from reachloop.services.common import Actor, ServiceError
from reachloop.services.workspaces import create_workspace, issue_api_key


async def _create_workspace(args: argparse.Namespace) -> None:
    settings = get_settings()
    db = Database(settings.admin_database_url, pool_size=1)
    try:
        async with db.unscoped() as session:
            workspace = await create_workspace(
                session,
                LocalKeyWrapper(settings.master_key_bytes),
                name=args.name,
                regulated_entity=args.regulated,
                a2p_declaration_ref=args.a2p_declaration,
            )
            key, _ = await issue_api_key(session, workspace.id, name="owner", role="owner")
    finally:
        await db.dispose()
    print(f"workspace_id: {workspace.id}")
    print(f"owner API key (shown once): {key}")


async def _create_api_key(args: argparse.Namespace) -> None:
    settings = get_settings()
    db = Database(settings.admin_database_url, pool_size=1)
    try:
        async with db.unscoped() as session:
            key, row = await issue_api_key(session, uuid.UUID(args.workspace), name=args.name, role=args.role)
    finally:
        await db.dispose()
    print(f"api_key_id: {row.id}")
    print(f"API key (shown once): {key}")


async def _data_api_spec(args: argparse.Namespace) -> None:
    from reachloop.api.data_spec import render  # noqa: PLC0415  only this command needs FastAPI's routes

    document = render()
    if args.out is None:
        print(document, end="")
        return
    args.out.write_text(document, encoding="utf-8", newline="\n")
    print(f"wrote {args.out}")


async def _sarvam_tools(args: argparse.Namespace) -> None:
    """The API tools to set up in the Sarvam app's dashboard, from the schemas the API enforces."""
    from reachloop.agent.dashboard_tools import render_json, render_markdown  # noqa: PLC0415

    api_url = args.api_url or get_settings().public_api_url
    document = render_json(api_url) if args.format == "json" else render_markdown(api_url)
    if args.out is None:
        print(document, end="")
        return
    args.out.write_text(document, encoding="utf-8", newline="\n")
    print(f"wrote {args.out}")


async def _create_platform_admin(args: argparse.Namespace) -> None:
    """The first platform admin is made here; later ones can be added in the console."""
    settings = get_settings()
    db = Database(settings.admin_database_url, pool_size=1)
    try:
        async with db.platform() as session:
            key, admin = await platform.issue_admin(
                session,
                name=args.name,
                email=args.email,
                allowed_cidrs=args.allow or [],
                created_by="operator-cli",
            )
            session.add(
                PlatformAuditEvent(
                    admin_id=None,
                    actor="system:operator-cli",
                    action="admin_added",
                    target_type="platform_admin",
                    target_id=str(admin.id),
                    data={"name": args.name},
                )
            )
    finally:
        await db.dispose()
    print(f"platform_admin_id: {admin.id}")
    print(f"platform key (shown once; sign in to the console with it): {key}")


async def _revoke_platform_admin(args: argparse.Namespace) -> None:
    """Recovery: revoke a platform key from the command line, e.g. after a laptop is lost."""
    settings = get_settings()
    db = Database(settings.admin_database_url, pool_size=1)
    try:
        async with db.platform() as session:
            admin = await session.get(PlatformAdmin, uuid.UUID(args.id), with_for_update=True)
            if admin is None:
                raise SystemExit("no platform admin with that id")
            if admin.revoked_at is None:
                admin.revoked_at = datetime.now(UTC)
                admin.revoked_by = "system:operator-cli"
                session.add(
                    PlatformAuditEvent(
                        actor="system:operator-cli",
                        action="admin_revoked",
                        target_type="platform_admin",
                        target_id=str(admin.id),
                    )
                )
    finally:
        await db.dispose()
    print(f"revoked platform admin {args.id}")


async def _set_dnd(args: argparse.Namespace) -> None:
    """Development helper: record a DND registry result for a number."""
    settings = get_settings()
    phone = normalize_phone(args.phone, settings.default_phone_region)
    categories = [c.strip() for c in args.categories.split(",") if c.strip()]
    db = Database(settings.admin_database_url, pool_size=1)
    try:
        async with db.unscoped() as session:
            statement = insert(DndEntry).values(
                phone_hash=keyed_hash(phone.e164, settings.phone_hash_key_bytes),
                categories=categories,
                source="manual",
            )
            await session.execute(
                statement.on_conflict_do_update(
                    index_elements=[DndEntry.phone_hash],
                    set_={"categories": statement.excluded.categories, "source": "manual"},
                )
            )
    finally:
        await db.dispose()
    print(f"DND for {phone.masked}: {categories or 'not registered'}")


async def _top_up(args: argparse.Namespace) -> None:
    try:
        amount = Decimal(args.amount)
    except InvalidOperation:
        raise SystemExit("--amount must be a number of rupees") from None
    settings = get_settings()
    workspace_id = uuid.UUID(args.workspace)
    db = Database(settings.admin_database_url, pool_size=1)
    try:
        async with db.tenant(workspace_id) as session:
            await top_up(
                session, Actor("system", "operator-cli", "owner"), workspace_id, amount=amount, ref=args.ref
            )
            total = await balance(session, workspace_id)
    finally:
        await db.dispose()
    print(f"credited INR {amount}; balance INR {total.quantize(PAISA)}")


async def _test_call(args: argparse.Namespace) -> None:
    """Development only: ring one of the team's phones with a campaign's agent (services/test_calls)."""
    from reachloop.channels.sarvam_voice import SarvamVoiceClient
    from reachloop.dialler import build_call_services
    from reachloop.domain.campaigns.templates import template_registry
    from reachloop.services.campaigns import CampaignService
    from reachloop.services.dial_facts import platform_number
    from reachloop.services.dialler import DispatchError, SarvamDispatcher
    from reachloop.services.test_calls import TestCallService

    settings = get_settings()
    if not settings.sarvam_calling_configured:
        raise SystemExit("Sarvam calling is not configured: set the six REACHLOOP_SARVAM_* calling settings")
    keyring, calls, agent_calls = build_call_services(settings)
    db = Database(settings.database_url, pool_size=1)
    dispatcher = SarvamDispatcher(SarvamVoiceClient.from_settings(settings))
    try:
        service = TestCallService(
            settings,
            db,
            keyring,
            calls,
            agent_calls,
            CampaignService(template_registry(), platform_number=platform_number(settings)),
            dispatcher,
        )
        try:
            call = await service.place(
                uuid.UUID(args.workspace),
                uuid.UUID(args.campaign),
                phone=args.to,
                name=args.name,
                now=datetime.now(UTC),
            )
        except DispatchError as exc:
            raise SystemExit(f"Sarvam did not place the call: {exc}") from None
    finally:
        await dispatcher.close()
        await db.dispose()
    print(f"Ringing {call.to_masked} from {settings.platform_caller_number}.")
    print(f"call attempt: {call.attempt_id}")
    print(f"test campaign: {call.test_campaign_id} (version {call.version})")


async def _import_transcripts(args: argparse.Namespace) -> None:
    """Copy transcripts written as files before the call_transcripts table into it."""
    from reachloop.services.common import KeyRing
    from reachloop.services.transcript_import import import_transcripts
    from reachloop.storage.objects import LocalObjectStore

    settings = get_settings()
    if settings.env == "prod":
        raise SystemExit("Transcript files exist only in development object storage.")
    root = settings.object_dir
    if not root.is_dir():
        raise SystemExit(f"No object folder at {root.resolve()}; set REACHLOOP_OBJECT_DIR")
    db = Database(settings.admin_database_url, pool_size=1)
    try:
        report = await import_transcripts(
            db,
            KeyRing(LocalKeyWrapper(settings.master_key_bytes)),
            LocalObjectStore(root),
            root,
            dry_run=args.dry_run,
        )
    finally:
        await db.dispose()
    verb = "would import" if args.dry_run else "imported"
    print(f"{verb}: {report.imported}")
    print(f"already in the database: {report.already_in_database}")
    print(f"call no longer exists: {report.call_not_found}")
    for failure in report.failed:
        print(f"failed: {failure}")
    if report.failed:
        raise SystemExit(1)


# --- Cost to serve ----------------------------------------------------------------------------

EXPORTS = {
    "lines": cost_analysis.LINE_COLUMNS,
    "steps": cost_analysis.STEP_COLUMNS,
    "journeys": cost_analysis.JOURNEY_COLUMNS,
    "campaigns": cost_analysis.CAMPAIGN_COLUMNS,
}


@asynccontextmanager
async def _reader(workspace: str | None) -> AsyncIterator[AsyncSession]:
    """Inside one workspace when one is named; otherwise across workspaces, as the schema owner."""
    db = Database(get_settings().admin_database_url, pool_size=1)
    try:
        if workspace:
            async with db.tenant(uuid.UUID(workspace)) as session:
                yield session
        else:
            async with db.unscoped() as session:
                yield session
    finally:
        await db.dispose()


def _print_json(value: Any) -> None:
    print(json.dumps(value, indent=2, default=str, ensure_ascii=False))


def _scope(args: argparse.Namespace) -> cost_analysis.Scope:
    def when(text: str | None) -> datetime | None:
        if text is None:
            return None
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is None:
            raise SystemExit(f"{text!r} needs a time zone, e.g. 2026-12-01T00:00+05:30")
        return moment

    return cost_analysis.Scope(
        workspace_id=uuid.UUID(args.workspace) if args.workspace else None,
        campaign_id=uuid.UUID(args.campaign) if args.campaign else None,
        since=when(args.since),
        until=when(args.until),
    )


async def _costs_summary(args: argparse.Namespace) -> None:
    async with _reader(args.workspace) as session:
        _print_json(await cost_analysis.campaign_summary(session, uuid.UUID(args.campaign)))


async def _costs_journey(args: argparse.Namespace) -> None:
    async with _reader(args.workspace) as session:
        _print_json(
            await cost_analysis.journey_detail(session, uuid.UUID(args.campaign), uuid.UUID(args.contact))
        )


async def _costs_export(args: argparse.Namespace) -> None:
    scope = _scope(args)
    columns = EXPORTS[args.level]
    # A command-line tool writing its own output: a blocking file is fine while rows stream in.
    out = open(args.out, "w", newline="", encoding="utf-8") if args.out else sys.stdout  # noqa: SIM115, ASYNC230
    try:
        writer = csv.DictWriter(out, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        count = 0
        async with _reader(args.workspace) as session:
            if args.level == "lines":
                async for row in cost_analysis.iter_lines(session, scope):
                    writer.writerow(row)
                    count += 1
            else:
                reader = {
                    "steps": cost_analysis.steps,
                    "journeys": cost_analysis.journeys,
                    "campaigns": cost_analysis.campaigns,
                }[args.level]
                rows = await reader(session, scope)
                writer.writerows(rows)
                count = len(rows)
    finally:
        if out is not sys.stdout:
            out.close()
    if args.out:
        print(f"wrote {count} {args.level} to {args.out}")


def _add_costs(commands: Any) -> None:
    costs = commands.add_parser("costs", help="Cost to serve per line, step, journey and campaign")
    which = costs.add_subparsers(dest="costs_command", required=True)

    summary = which.add_parser("summary", help="One campaign: totals, unit costs, cost by kind and step")
    summary.add_argument("--campaign", required=True)
    summary.add_argument("--workspace", help="Read inside this workspace only")
    summary.set_defaults(run=_costs_summary)

    journey = which.add_parser("journey", help="One contact's journey in a campaign, step by step")
    journey.add_argument("--campaign", required=True)
    journey.add_argument("--contact", required=True)
    journey.add_argument("--workspace", help="Read inside this workspace only")
    journey.set_defaults(run=_costs_journey)

    export = which.add_parser("export", help="CSV for analysis; no names or phone numbers")
    export.add_argument("--level", choices=list(EXPORTS), default="steps")
    export.add_argument("--out", help="File to write; standard output when left out")
    export.add_argument("--workspace")
    export.add_argument("--campaign")
    export.add_argument("--since", help="ISO time with zone; lines and steps recorded at or after it")
    export.add_argument("--until", help="ISO time with zone; lines and steps recorded before it")
    export.set_defaults(run=_costs_export)


def _whatsapp_library(args: argparse.Namespace) -> None:
    library = message_library()
    for template in library.templates:
        buttons = " | ".join(b.text for b in template.buttons)
        print(f"{template.name} ({template.category.value}, {template.language.value}): {template.purpose}")
        print(f"    {template.render(library.samples)!r}")
        if buttons:
            print(f"    buttons: {buttons}")
    for flow in library.flows:
        print(f"flow {flow.name} ({flow.category}): {flow.purpose}")


def _platform_account() -> tuple[Any, str]:
    settings = get_settings()
    cloud = build_whatsapp_cloud(settings)
    if cloud is None or not settings.whatsapp_business_account_id:
        raise SystemExit(
            "needs REACHLOOP_WHATSAPP_MODE=cloud_api, the platform number's access token and "
            "REACHLOOP_WHATSAPP_BUSINESS_ACCOUNT_ID"
        )
    return cloud, settings.whatsapp_business_account_id


async def _submit_templates(args: argparse.Namespace) -> None:
    library = message_library()
    chosen = [t for t in library.templates if not args.only or t.name in args.only]
    if args.only and len(chosen) != len(set(args.only)):
        raise SystemExit(f"unknown template in {args.only}; see `whatsapp library`")
    if args.dry_run:
        _print_json([t.creation_payload(library.samples) for t in chosen])
        return
    cloud, waba_id = _platform_account()
    for template in chosen:
        result = await cloud.create_template(waba_id, template.creation_payload(library.samples))
        state = result.status or "submitted" if result.ok else "refused"
        print(f"{template.name}: {state}" + (f" ({result.error})" if result.error else ""))


async def _check_whatsapp(args: argparse.Namespace) -> None:
    settings = get_settings()
    cloud, waba_id = _platform_account()
    facts = await whatsapp_readiness.gather(cloud, waba_id)
    checks = whatsapp_readiness.readiness(
        facts,
        message_library(),
        waba_id=waba_id,
        display_number=settings.whatsapp_display_number,
        app_secret=bool(settings.whatsapp_app_secret and settings.whatsapp_app_secret.get_secret_value()),
        verify_token=bool(
            settings.whatsapp_verify_token and settings.whatsapp_verify_token.get_secret_value()
        ),
        flows_enabled=settings.whatsapp_flows,
    )
    if args.json:
        _print_json([{**c.__dict__, "level": c.level.value} for c in checks])
    else:
        print(whatsapp_readiness.report(checks))
    if not whatsapp_readiness.ready(checks):
        raise SystemExit(1)


async def _publish_flows(args: argparse.Namespace) -> None:
    library = message_library()
    if args.dry_run:
        _print_json({f.name: f.definition for f in library.flows})
        return
    cloud, waba_id = _platform_account()
    for flow in library.flows:
        result = await cloud.create_flow(waba_id, flow.name, [flow.category], flow.definition)
        state = f"published as {result.provider_id}" if result.ok else "refused"
        print(f"{flow.name}: {state}" + (f" ({result.error})" if result.error else ""))
    print("Set REACHLOOP_WHATSAPP_FLOWS=true once every Flow above is published.")


def _add_whatsapp(commands: Any) -> None:
    whatsapp = commands.add_parser("whatsapp", help="The platform's WhatsApp templates and Flows")
    which = whatsapp.add_subparsers(dest="whatsapp_command", required=True)

    library = which.add_parser("library", help="List the ready-made templates and Flows")
    library.set_defaults(run=_whatsapp_library_async)

    submit = which.add_parser(
        "submit-templates", help="Submit the templates for approval on the platform number"
    )
    submit.add_argument("--only", nargs="+", help="Template names; all of them when left out")
    submit.add_argument("--dry-run", action="store_true", help="Print the requests instead of sending them")
    submit.set_defaults(run=_submit_templates)

    flows = which.add_parser("publish-flows", help="Create and publish the Flows on the platform number")
    flows.add_argument("--dry-run", action="store_true", help="Print the Flow JSON instead of sending it")
    flows.set_defaults(run=_publish_flows)

    check = which.add_parser(
        "check",
        help="Is the platform number ready: system-user token, number, webhook, templates, Flows",
    )
    check.add_argument("--json", action="store_true", help="One object per check")
    check.set_defaults(run=_check_whatsapp)


async def _language_review_export(args: argparse.Namespace) -> None:
    items, voices = language_review.collect_items(), language_review.collect_voices()
    files: dict[str, list[str]] = {}
    if args.voices:
        settings = get_settings()
        key = settings.sarvam_api_key.get_secret_value().strip() if settings.sarvam_api_key else ""
        if not key:
            raise SystemExit("voice samples need REACHLOOP_SARVAM_API_KEY")
        samples = await language_review.write_voice_samples(voices, items, Path(args.voices), key)
        files = samples.files
        for problem in samples.problems:
            print(f"sample skipped: {problem}", file=sys.stderr)
        print(f"{sum(len(f) for f in files.values())} voice samples in {args.voices}")
    language_review.write_workbook(items, voices, Path(args.out), files)
    for language in language_review.REVIEWED:
        count = sum(1 for i in items if i.language is language)
        heard = sum(1 for v in voices if v.language is language)
        print(f"{language_review.SHEET[language]}: {count} texts, {heard} voice(s)")
    print(f"Wrote {args.out}")


async def _language_review_check(args: argparse.Namespace) -> None:
    answers, voice_answers, signed = language_review.read_workbook(Path(args.file))
    findings = language_review.check_answers(
        language_review.collect_items(), language_review.collect_voices(), answers, voice_answers, signed
    )
    print(language_review.report(findings))
    if not all(f.done for f in findings):
        raise SystemExit(1)


def _add_language_review(commands: Any) -> None:
    review = commands.add_parser(
        "language-review", help="The native-speaker review of every Hindi and Malayalam text"
    )
    which = review.add_subparsers(dest="language_review_command", required=True)

    export = which.add_parser("export", help="Write the review workbook, and voice samples with --voices")
    export.add_argument("--out", required=True, help="The .xlsx file to write")
    export.add_argument("--voices", help="A folder for 8 kHz voice samples; needs a Sarvam API key")
    export.set_defaults(run=_language_review_export)

    check = which.add_parser("check", help="Read a returned workbook against the code as it is now")
    check.add_argument("--file", required=True, help="The returned .xlsx file")
    check.set_defaults(run=_language_review_check)


async def _whatsapp_library_async(args: argparse.Namespace) -> None:
    _whatsapp_library(args)


def _rate(hits: int, total: int) -> float | None:
    return round(hits / total, 3) if total else None


async def _cache_ping(args: argparse.Namespace) -> None:
    from reachloop.runtime import build_cache

    cache = build_cache(get_settings(), process="cli")
    try:
        if cache.kind == "off":
            raise SystemExit("No cache: REACHLOOP_REDIS_URL is unset.")
        if not await cache.ping():
            raise SystemExit("The cache did not answer.")
        print("The cache answers.")
    finally:
        await cache.aclose()


async def _cache_stats(args: argparse.Namespace) -> None:
    """Knowledge-search hit rates from the cache's counters, and the share of prompt tokens the model
    provider served from its own prompt cache, from the usage records. Together they say whether the
    caches earn their place, and whether a semantic cache would add anything."""
    from sqlalchemy import func, select

    from reachloop.db.models import UsageRecord
    from reachloop.runtime import build_cache

    if not 1 <= args.days <= 40:
        raise SystemExit("--days must be between 1 and 40")
    cache = build_cache(get_settings(), process="cli")
    try:
        counters = await cache.stats(args.days)
    finally:
        await cache.aclose()

    days: dict[str, dict[str, Any]] = {}
    totals: dict[str, dict[str, int]] = {}
    for day, values in counters.items():
        per: dict[str, dict[str, int]] = {}
        for name, count in values.items():
            kind, _, rest = name.partition(":")
            if kind != "search":
                continue
            purpose, _, outcome = rest.rpartition(":")
            per.setdefault(purpose, {}).setdefault(outcome, 0)
            per[purpose][outcome] += count
            totals.setdefault(purpose, {}).setdefault(outcome, 0)
            totals[purpose][outcome] += count
        days[day] = {
            purpose: {**c, "hit_rate": _rate(c.get("hit", 0), c.get("hit", 0) + c.get("miss", 0))}
            for purpose, c in per.items()
        }

    since = datetime.now(UTC) - timedelta(days=args.days)
    async with _reader(args.workspace) as session:
        rows = (
            await session.execute(
                select(
                    UsageRecord.kind,
                    func.count(),
                    func.coalesce(func.sum(UsageRecord.input_tokens), 0),
                    func.coalesce(func.sum(UsageRecord.cached_tokens), 0),
                )
                .where(UsageRecord.created_at >= since, UsageRecord.input_tokens.is_not(None))
                .group_by(UsageRecord.kind)
                .order_by(UsageRecord.kind)
            )
        ).all()
    _print_json(
        {
            "cache": cache.kind,
            "days": args.days,
            "knowledge_search": {
                "total": {
                    purpose: {**c, "hit_rate": _rate(c.get("hit", 0), c.get("hit", 0) + c.get("miss", 0))}
                    for purpose, c in totals.items()
                },
                "by_day": days,
            },
            "prompt_cache": [
                {
                    "kind": kind,
                    "requests": requests,
                    "input_tokens": int(prompt),
                    "cached_tokens": int(cached),
                    "cached_share": _rate(int(cached), int(prompt)),
                }
                for kind, requests, prompt, cached in rows
            ],
        }
    )


async def _cache_purge(args: argparse.Namespace) -> None:
    """Remove a workspace's cached material at once, for example when the workspace is deleted."""
    from reachloop.cache import workspace_pattern
    from reachloop.runtime import build_cache

    workspace = uuid.UUID(args.workspace)
    cache = build_cache(get_settings(), process="cli")
    try:
        if cache.kind == "off":
            raise SystemExit("No cache: REACHLOOP_REDIS_URL is unset.")
        removed = await cache.purge(workspace_pattern(workspace))
    finally:
        await cache.aclose()
    print(f"Removed {removed} cached entries of workspace {workspace}.")


def _add_cache(commands: Any) -> None:
    cache = commands.add_parser("cache", help="The shared Redis cache: check, measure, purge")
    which = cache.add_subparsers(dest="cache_command", required=True)

    ping = which.add_parser("ping", help="Check that the cache answers")
    ping.set_defaults(run=_cache_ping)

    stats = which.add_parser("stats", help="Knowledge-search hit rates and the prompt-cache share")
    stats.add_argument("--days", type=int, default=7, help="How many days back, 1 to 40")
    stats.add_argument("--workspace", help="Prompt-cache figures for one workspace only")
    stats.set_defaults(run=_cache_stats)

    purge = which.add_parser("purge", help="Delete every cached entry of one workspace")
    purge.add_argument("--workspace", required=True)
    purge.set_defaults(run=_cache_purge)


# --- Logs ----------------------------------------------------------------------------------------


def _log_query(args: argparse.Namespace, *, default_since: str) -> tuple[str | Path, log_query.Query]:
    """Where to read (the database's address, or a log folder) and what to match."""
    equals = {}
    for flag, key in _LOG_ID_FLAGS.items():
        value = getattr(args, flag, None)
        if value:
            equals[key] = value
    for pair in getattr(args, "field", None) or []:
        key, sep, value = pair.partition("=")
        if not sep:
            raise ValueError(f"--field takes key=value, not {pair!r}")
        equals[key] = value
    since = args.since or default_since
    query = log_query.Query(
        since=None if since == "all" else log_query.parse_time(since),
        until=log_query.parse_time(args.until) if getattr(args, "until", None) else None,
        min_level=getattr(args, "level", None),
        events=getattr(args, "event", None) or [],
        equals=equals,
        any_id=getattr(args, "id", None),
        text=getattr(args, "text", None),
        processes=args.process or [],
    )
    settings = get_settings()
    source = args.source or ("files" if args.dir or not settings.log_to_db else "db")
    if source == "db":
        # The schema owner: the application role cannot read app_logs.
        return asyncpg_dsn(settings.admin_database_url), query
    log_dir = args.dir or settings.log_dir
    if not log_dir.is_dir():
        raise SystemExit(f"No logs in {log_dir}: start a process, or give --dir.")
    return log_dir, query


async def _matching(args: argparse.Namespace, default_since: str) -> tuple[Any, log_query.ReadStats | None]:
    where, query = _log_query(args, default_since=default_since)
    if isinstance(where, str):
        return await log_query.search_db(where, query, latest=args.limit or None), None
    stats = log_query.ReadStats()
    return log_query.search(where, query, stats), stats


def _print_entries(entries: Any, args: argparse.Namespace, stats: log_query.ReadStats | None) -> None:
    kept: collections.deque[dict[str, Any]] = collections.deque(maxlen=args.limit or None)
    total = 0
    for entry in entries:
        total += 1
        kept.append(entry)
    for entry in kept:
        print(json.dumps(entry, ensure_ascii=False) if args.json else log_query.format_line(entry))
    if not args.json:
        shown = f"the latest {len(kept)} of {total}" if len(kept) < total else f"{total}"
        if stats is None:
            print(f"-- {shown} matching lines, from app_logs", file=sys.stderr)
        else:
            note = f"; {stats.unreadable} unreadable lines skipped" if stats.unreadable else ""
            print(f"-- {shown} matching lines, from {stats.files} files{note}", file=sys.stderr)


async def _logs_search(args: argparse.Namespace) -> None:
    entries, stats = await _matching(args, "24h")
    _print_entries(entries, args, stats)


async def _logs_trace(args: argparse.Namespace) -> None:
    entries, stats = await _matching(args, "30d")
    _print_entries(entries, args, stats)


async def _logs_summary(args: argparse.Namespace) -> None:
    where, query = _log_query(args, default_since="24h")
    if isinstance(where, str):
        summary = await log_query.summarise_db(where, query)
    else:
        summary = log_query.summarise(log_query.search(where, query))
    print(summary.render(top=args.top))


_LOG_ID_FLAGS = {
    "workspace": "workspace_id",
    "campaign": "campaign_id",
    "contact": "contact_id",
    "attempt": "attempt_id",
    "request": "request_id",
    "job": "job_id",
}


def _add_logs(commands: Any) -> None:
    logs = commands.add_parser(
        "logs", help="Search, trace and summarise the JSON Lines logs (REACHLOOP_LOG_DIR)"
    )
    which = logs.add_subparsers(dest="logs_command", required=True)

    def common(p: argparse.ArgumentParser, since_help: str) -> None:
        p.add_argument("--since", help=f"30m, 2h, 7d, a date or a time (UTC), or all; default {since_help}")
        p.add_argument("--until", help="Same forms as --since")
        p.add_argument("--process", action="append", choices=("api", "worker", "dialler"))
        p.add_argument(
            "--source",
            choices=("db", "files"),
            help="The app_logs table (the default when REACHLOOP_LOG_TO_DB is on) or the log files",
        )
        p.add_argument("--dir", type=Path, help="A log folder, such as a copy of a server's; reads files")

    def ids(p: argparse.ArgumentParser) -> None:
        for flag in _LOG_ID_FLAGS:
            p.add_argument(f"--{flag}", metavar="ID")
        p.add_argument("--field", action="append", metavar="KEY=VALUE", help="Any other field; repeat")

    def output(p: argparse.ArgumentParser) -> None:
        p.add_argument("--json", action="store_true", help="The lines as stored, one JSON object each")
        p.add_argument("--limit", type=int, default=200, help="Show the latest N; 0 shows all (default 200)")

    search = which.add_parser("search", help="Lines matching every filter given, oldest first")
    common(search, "24h")
    ids(search)
    search.add_argument("--level", choices=tuple(log_query.LEVELS), help="This level and above")
    search.add_argument("--event", action="append", help="An event name or pattern, e.g. llm.* ; repeat")
    search.add_argument("--text", help="Words in the message or the error")
    output(search)
    search.set_defaults(run=_logs_search)

    trace = which.add_parser(
        "trace", help="Everything logged about one id: a request, call attempt, contact, job, run..."
    )
    trace.add_argument("id")
    common(trace, "30d")
    output(trace)
    trace.set_defaults(run=_logs_trace)

    summary = which.add_parser(
        "summary", help="Errors grouped, slow routes, model cost and latency, jobs, calls, WhatsApp"
    )
    common(summary, "24h")
    ids(summary)
    summary.add_argument("--top", type=int, default=15, help="Rows per table (default 15)")
    summary.set_defaults(run=_logs_summary)


def main(argv: list[str] | None = None) -> None:
    # Template bodies hold emoji, which a Windows console's code page cannot print.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    parser = argparse.ArgumentParser(prog="reachloop")
    commands = parser.add_subparsers(dest="command", required=True)

    workspace = commands.add_parser("create-workspace", help="Create a workspace and its owner API key")
    workspace.add_argument("--name", required=True)
    workspace.add_argument(
        "--regulated", action="store_true", help="RBI, SEBI, IRDAI or PFRDA regulated entity"
    )
    workspace.add_argument(
        "--a2p-declaration", help="Reference of the A2P declaration filed with the operator"
    )
    workspace.set_defaults(run=_create_workspace)

    api_key = commands.add_parser("create-api-key", help="Issue another API key for a workspace")
    api_key.add_argument("--workspace", required=True)
    api_key.add_argument("--role", required=True, choices=ROLES)
    api_key.add_argument("--name", required=True)
    api_key.set_defaults(run=_create_api_key)

    padmin = commands.add_parser(
        "create-platform-admin", help="Create a platform admin and print their platform key (rlp_...)"
    )
    padmin.add_argument("--name", required=True)
    padmin.add_argument("--email")
    padmin.add_argument(
        "--allow", action="append", metavar="CIDR", help="Only from this address range; repeat for more"
    )
    padmin.set_defaults(run=_create_platform_admin)

    prevoke = commands.add_parser("revoke-platform-admin", help="Revoke a platform admin's key")
    prevoke.add_argument("--id", required=True)
    prevoke.set_defaults(run=_revoke_platform_admin)

    spec = commands.add_parser("data-api-spec", help="Write the data API's OpenAPI document")
    spec.add_argument("--out", type=Path, help="File to write; prints it when left out")
    spec.set_defaults(run=_data_api_spec)

    tools = commands.add_parser(
        "sarvam-tools", help="Print the API tools to set up in the Sarvam app, with their exact settings"
    )
    tools.add_argument("--format", choices=("markdown", "json"), default="markdown")
    tools.add_argument("--api-url", help="Public API address; REACHLOOP_PUBLIC_API_URL when left out")
    tools.add_argument("--out", type=Path, help="File to write; prints it when left out")
    tools.set_defaults(run=_sarvam_tools)

    dnd = commands.add_parser("set-dnd", help="Development only: record a number's DND categories")
    dnd.add_argument("--phone", required=True)
    dnd.add_argument("--categories", default="", help="Comma-separated, e.g. all or education,real_estate")
    dnd.set_defaults(run=_set_dnd)

    credit = commands.add_parser("top-up", help="Add prepaid credit to a workspace after payment")
    credit.add_argument("--workspace", required=True)
    credit.add_argument("--amount", required=True, help="Rupees, e.g. 5000")
    credit.add_argument("--ref", required=True, help="Payment or invoice reference; each is credited once")
    credit.set_defaults(run=_top_up)

    test_call = commands.add_parser(
        "test-call",
        help="Development only: ring a phone in REACHLOOP_TEST_CALL_NUMBERS with a campaign's agent",
    )
    test_call.add_argument("--workspace", required=True)
    test_call.add_argument("--campaign", required=True, help="The real campaign; its draft is tested")
    test_call.add_argument("--to", required=True, help="A number listed in REACHLOOP_TEST_CALL_NUMBERS")
    test_call.add_argument("--name", help="The name the agent greets you by")
    test_call.set_defaults(run=_test_call)

    transcripts = commands.add_parser(
        "import-transcripts",
        help="Copy call transcripts stored as files in REACHLOOP_OBJECT_DIR into the database",
    )
    transcripts.add_argument("--dry-run", action="store_true", help="Check and count; write nothing")
    transcripts.set_defaults(run=_import_transcripts)

    _add_costs(commands)
    _add_whatsapp(commands)
    _add_language_review(commands)
    _add_cache(commands)
    _add_logs(commands)

    args = parser.parse_args(argv)
    try:
        asyncio.run(args.run(args))
    except ServiceError as exc:
        raise SystemExit(str(exc)) from None
    except ValueError as exc:  # a malformed id or time
        raise SystemExit(f"invalid argument: {exc}") from None


if __name__ == "__main__":
    main()
