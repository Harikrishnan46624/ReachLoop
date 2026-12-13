"""Readiness checks run before a campaign version can be published.

Publishing is the gate between configuration and real calls, so these checks fail closed:
anything unknown counts as not ready.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from uuid import UUID

from reachloop.domain.campaigns.spec import CampaignSpec, PlaybookAction
from reachloop.domain.compliance.rules import REQUIRED_SERIES, CampaignType


@dataclass(frozen=True, slots=True)
class CallerIdInfo:
    series: str | None  # None for a number in neither the 140 nor the 1600 series
    declared: bool
    active: bool
    any_series: bool = False  # may call for any campaign type whatever its series


@dataclass(frozen=True, slots=True)
class PublishContext:
    workspace_a2p_declared: bool
    workspace_regulated: bool
    caller_ids: Mapping[UUID, CallerIdInfo]
    knowledge_approved: bool  # False when no knowledge set is attached
    # The platform's number, which a campaign that attaches no caller ID calls from; None while
    # the platform has no calling number set up.
    platform_caller: CallerIdInfo | None = None
    approved_whatsapp_templates: frozenset[tuple[str, str]] = field(
        default_factory=frozenset
    )  # (name, language)


@dataclass(frozen=True, slots=True)
class CheckFailure:
    code: str
    message: str


def run_publish_checks(spec: CampaignSpec, ctx: PublishContext) -> list[CheckFailure]:
    failures: list[CheckFailure] = []

    def fail(code: str, message: str) -> None:
        failures.append(CheckFailure(code, message))

    if not spec.institution_name.strip():
        fail("institution_name_missing", "Set the institution name the agent introduces itself with.")

    if not ctx.workspace_a2p_declared:
        fail("a2p_not_declared", "The workspace has no A2P declaration on record with the operator.")

    if spec.campaign_type is CampaignType.SERVICE and not ctx.workspace_regulated:
        fail(
            "service_needs_regulated_entity",
            "Service campaigns on 1600-series numbers are only for RBI, SEBI, IRDAI or PFRDA "
            "regulated entities and government.",
        )

    required_series = REQUIRED_SERIES[spec.campaign_type].value
    if not spec.caller_id_ids:
        # No caller ID of the workspace's own: the campaign calls from the platform's number.
        platform = ctx.platform_caller
        if platform is None:
            fail(
                "caller_id_missing",
                "Attach a caller ID of your own: the platform's calling number is not set up yet.",
            )
        else:
            if not platform.declared:
                fail(
                    "caller_id_not_declared",
                    "The platform's calling number has no A2P declaration proof yet. "
                    "Attach a declared caller ID of your own instead.",
                )
            if not platform.any_series and platform.series != required_series:
                found = f"{platform.series}-series" if platform.series else "in neither series"
                fail(
                    "caller_id_series_mismatch",
                    f"A {spec.campaign_type.value} campaign dials from {required_series}-series numbers; "
                    f"the platform's number is {found}. Attach a caller ID of your own instead.",
                )
    for caller_id in spec.caller_id_ids:
        info = ctx.caller_ids.get(caller_id)
        if info is None:
            fail("caller_id_unknown", f"Caller ID {caller_id} does not exist in this workspace.")
            continue
        if not info.active:
            fail("caller_id_inactive", f"Caller ID {caller_id} is not active.")
        if not info.declared:
            fail("caller_id_not_declared", f"Caller ID {caller_id} has no A2P declaration proof.")
        if info.series != required_series:
            fail(
                "caller_id_series_mismatch",
                f"A {spec.campaign_type.value} campaign dials from {required_series}-series numbers; "
                f"caller ID {caller_id} is {info.series}-series.",
            )

    if spec.knowledge.knowledge_set_id is None:
        fail("knowledge_missing", "Attach a knowledge set; the agent answers only from it.")
    elif not ctx.knowledge_approved:
        fail("knowledge_not_approved", "The institution must approve the knowledge pack first.")

    used_templates = {
        step.template
        for rule in spec.playbook
        for step in rule.steps
        if step.action is PlaybookAction.SEND_WHATSAPP and step.template
    }
    for template in spec.whatsapp_templates:
        if template.name in used_templates and (
            (template.name, template.language.value) not in ctx.approved_whatsapp_templates
        ):
            fail(
                "whatsapp_template_not_approved",
                f"WhatsApp template {template.name!r} ({template.language.value}) is not approved yet.",
            )

    return failures
