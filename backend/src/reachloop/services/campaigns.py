"""Campaigns: create from a template, edit the draft, publish immutable versions, preview eligibility."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections import Counter
from datetime import datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from reachloop.db.models import (
    CallerId,
    Campaign,
    CampaignContact,
    CampaignVersion,
    Contact,
    KnowledgeSet,
    WhatsAppTemplateRecord,
    Workspace,
)
from reachloop.domain.campaigns.publish_checks import (
    CallerIdInfo,
    CheckFailure,
    PublishContext,
    run_publish_checks,
)
from reachloop.domain.campaigns.spec import CampaignSpec
from reachloop.domain.campaigns.templates import TemplateNotFound, TemplateRegistry
from reachloop.domain.compliance.eligibility import evaluate_dial
from reachloop.services.common import Actor, audit, conflict, invalid, not_found
from reachloop.services.dial_facts import DialingNumber, dialing_number, load_dial_facts


def spec_digest(spec_json: dict[str, Any]) -> str:
    canonical = json.dumps(spec_json, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _validation_details(error: ValidationError) -> list[dict[str, Any]]:
    return [
        {"location": ".".join(str(p) for p in e["loc"]), "message": e["msg"]}
        for e in error.errors(include_url=False, include_input=False)
    ]


class CampaignService:
    def __init__(self, templates: TemplateRegistry, *, platform_number: DialingNumber | None = None) -> None:
        self._templates = templates
        # The platform's calling number, for campaigns that attach no caller ID of their own.
        self._platform_number = platform_number

    async def create(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        *,
        name: str,
        template_key: str,
        template_version: str | None,
    ) -> Campaign:
        try:
            template = self._templates.get(template_key, template_version)
        except TemplateNotFound as exc:
            raise invalid("template_not_found", str(exc)) from exc
        campaign = Campaign(
            id=uuid.uuid4(),
            workspace_id=workspace_id,
            name=name,
            campaign_type=template.spec.campaign_type.value,
            template_key=template.meta.key,
            template_version=template.meta.version,
            status="draft",
            draft_spec=template.spec.model_dump(mode="json"),
            draft_revision=1,
        )
        session.add(campaign)
        await session.flush()
        audit(
            session,
            workspace_id,
            actor,
            "campaign.created",
            target_type="campaign",
            target_id=campaign.id,
            data={"template": f"{template.meta.key}@{template.meta.version}"},
        )
        return campaign

    async def get(
        self, session: AsyncSession, campaign_id: uuid.UUID, *, for_update: bool = False
    ) -> Campaign:
        query = select(Campaign).where(Campaign.id == campaign_id)
        if for_update:
            query = query.with_for_update()
        campaign = await session.scalar(query)
        if campaign is None:
            raise not_found("Campaign")
        return campaign

    async def list(self, session: AsyncSession) -> list[Campaign]:
        return list(await session.scalars(select(Campaign).order_by(Campaign.created_at.desc())))

    async def update_draft(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        campaign_id: uuid.UUID,
        *,
        revision: int,
        changes: dict[str, Any],
    ) -> Campaign:
        """Replace top-level parts of the draft. `revision` guards against overwriting someone else's edit."""
        campaign = await self.get(session, campaign_id, for_update=True)
        if campaign.status in ("completed", "archived"):
            raise conflict("campaign_closed", "A completed or archived campaign cannot be edited.")
        if revision != campaign.draft_revision:
            raise conflict(
                "stale_revision", f"The draft is at revision {campaign.draft_revision}; reload and retry."
            )
        try:
            spec = CampaignSpec.model_validate({**campaign.draft_spec, **changes})
        except ValidationError as exc:
            raise invalid(
                "spec_invalid", "The campaign draft is not valid.", _validation_details(exc)
            ) from exc
        if campaign.current_version is not None and spec.campaign_type.value != campaign.campaign_type:
            raise conflict("campaign_type_locked", "The campaign type cannot change after publishing.")
        campaign.draft_spec = spec.model_dump(mode="json")
        campaign.campaign_type = spec.campaign_type.value
        campaign.draft_revision += 1
        audit(
            session,
            workspace_id,
            actor,
            "campaign.draft_updated",
            target_type="campaign",
            target_id=campaign_id,
            data={"parts": sorted(changes), "revision": campaign.draft_revision},
        )
        return campaign

    async def publish(
        self,
        session: AsyncSession,
        actor: Actor,
        workspace_id: uuid.UUID,
        campaign_id: uuid.UUID,
        *,
        version: int,
    ) -> CampaignVersion:
        """Freeze the draft as `version`. Publishing is a human approval step and is audited."""
        campaign = await self.get(session, campaign_id, for_update=True)
        expected = (campaign.current_version or 0) + 1
        if version != expected:
            raise conflict("version_mismatch", f"The next version of this campaign is {expected}.")
        spec = CampaignSpec.model_validate(campaign.draft_spec)
        failures = await self.readiness(session, workspace_id, spec)
        if failures:
            raise invalid(
                "publish_blocked",
                "The campaign is not ready to publish.",
                [{"code": f.code, "message": f.message} for f in failures],
            )
        published = CampaignVersion(
            workspace_id=workspace_id,
            campaign_id=campaign_id,
            version=version,
            spec=campaign.draft_spec,
            spec_sha256=spec_digest(campaign.draft_spec),
            template_key=campaign.template_key,
            template_version=campaign.template_version,
            published_by=actor.ref,
        )
        session.add(published)
        campaign.current_version = version
        if campaign.status == "draft":
            campaign.status = "published"
        await session.flush()
        audit(
            session,
            workspace_id,
            actor,
            "campaign.published",
            target_type="campaign",
            target_id=campaign_id,
            data={"version": version, "spec_sha256": published.spec_sha256},
        )
        return published

    async def get_version(
        self, session: AsyncSession, campaign_id: uuid.UUID, version: int
    ) -> CampaignVersion:
        found = await session.scalar(
            select(CampaignVersion).where(
                CampaignVersion.campaign_id == campaign_id, CampaignVersion.version == version
            )
        )
        if found is None:
            raise not_found("Campaign version")
        return found

    async def readiness(
        self, session: AsyncSession, workspace_id: uuid.UUID, spec: CampaignSpec
    ) -> list[CheckFailure]:
        """What still stops `spec` from being published; empty when it is ready."""
        return run_publish_checks(spec, await self._publish_context(session, workspace_id, spec))

    async def _publish_context(
        self, session: AsyncSession, workspace_id: uuid.UUID, spec: CampaignSpec
    ) -> PublishContext:
        workspace = await session.get(Workspace, workspace_id)
        if workspace is None:
            raise not_found("Workspace")
        callers = (
            await session.scalars(select(CallerId).where(CallerId.id.in_(spec.caller_id_ids)))
            if spec.caller_id_ids
            else []
        )
        knowledge_approved = False
        if spec.knowledge.knowledge_set_id is not None:
            knowledge = await session.get(KnowledgeSet, spec.knowledge.knowledge_set_id)
            knowledge_approved = knowledge is not None and knowledge.status == "approved"
        approved = await session.execute(
            select(WhatsAppTemplateRecord.name, WhatsAppTemplateRecord.language).where(
                WhatsAppTemplateRecord.status == "approved"
            )
        )
        return PublishContext(
            workspace_a2p_declared=bool(workspace.a2p_declaration_ref),
            workspace_regulated=workspace.regulated_entity,
            caller_ids={
                c.id: CallerIdInfo(
                    series=c.series, declared=c.declaration_ref is not None, active=c.status == "active"
                )
                for c in callers
            },
            knowledge_approved=knowledge_approved,
            platform_caller=self._platform_number.info() if self._platform_number else None,
            approved_whatsapp_templates=frozenset((n, lang) for n, lang in approved.all()),
        )

    async def eligibility_preview(
        self, session: AsyncSession, campaign_id: uuid.UUID, *, now: datetime
    ) -> dict[str, Any]:
        """Run the dial check for every open contact in the campaign, as the dialler would right now.

        Uses the latest published version, or the draft if nothing is published yet.
        """
        campaign = await self.get(session, campaign_id)
        if campaign.current_version is not None:
            spec_json = (await self.get_version(session, campaign_id, campaign.current_version)).spec
            source = f"version {campaign.current_version}"
        else:
            spec_json, source = campaign.draft_spec, "draft"
        spec = CampaignSpec.model_validate(spec_json)

        rows = (
            await session.execute(
                select(CampaignContact, Contact)
                .join(Contact, Contact.id == CampaignContact.contact_id)
                .where(
                    CampaignContact.campaign_id == campaign_id,
                    CampaignContact.status.in_(("pending", "in_progress")),
                )
            )
        ).all()
        number = await dialing_number(session, spec, self._platform_number)
        facts = await load_dial_facts(session, spec, rows, now=now, number=number)

        reasons = Counter[str]()
        callable_now = permanently_blocked = 0
        for _, contact in rows:
            decision = evaluate_dial(facts[contact.id], now)
            callable_now += decision.allowed
            permanently_blocked += decision.permanently_blocked
            reasons.update(block.value for block in decision.blocks)

        return {
            "campaign_id": str(campaign_id),
            "spec_source": source,
            "evaluated_at": now.isoformat(),
            "open_contacts": len(rows),
            "callable_now": callable_now,
            "permanently_blocked": permanently_blocked,
            "waiting": len(rows) - callable_now - permanently_blocked,
            "blocks": dict(reasons.most_common()),
        }
