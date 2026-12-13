import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, CircleAlert, Rocket } from "lucide-react";
import { useState } from "react";
import { Link, useSearchParams } from "react-router";
import { ApiError } from "../../api/client";
import { api } from "../../api/endpoints";
import {
  keys,
  useCallerIds,
  useKnowledgeSets,
  usePlatformCallerId,
  useWhatsappTemplates,
  useWorkspace,
} from "../../api/queries";
import type {
  CallerId,
  CampaignDetail,
  CampaignSpec,
  KnowledgeSet,
  PlatformCallerId,
  WhatsAppTemplateRecord,
  Workspace,
} from "../../api/types";
import { ErrorBox, useToast } from "../../components/feedback";
import { Button, Card, CardBody, CardHeader, ConfirmDialog, Notice, Spinner } from "../../components/ui";
import { PUBLISH_FIXES } from "../../lib/labels";

interface Check {
  code: string;
  ok: boolean;
  label: string;
  detail?: string;
}

/** A preview of domain/campaigns/publish_checks.py, so problems show before anyone presses Publish.
 * The server runs the real checks on publish and its answer wins. A campaign that attaches no
 * caller ID of its own calls from ReachLoop's number (`platform`), which must pass the same checks. */
export function readinessChecks(
  spec: CampaignSpec,
  workspace: Workspace,
  callerIds: CallerId[],
  knowledgeSets: KnowledgeSet[],
  templates: WhatsAppTemplateRecord[],
  platform: PlatformCallerId | null = null,
): Check[] {
  const series = spec.campaign_type === "promotional" ? "140" : "1600";
  const attached = spec.caller_id_ids.map((id) => callerIds.find((c) => c.id === id));
  const knowledge = knowledgeSets.find((k) => k.id === spec.knowledge.knowledge_set_id);
  const used = new Set(
    spec.playbook
      .flatMap((r) => r.steps)
      .filter((s) => s.action === "send_whatsapp")
      .map((s) => s.template),
  );
  const unapproved = spec.whatsapp_templates.filter(
    (t) =>
      used.has(t.name) &&
      !templates.some((r) => r.name === t.name && r.language === t.language && r.status === "approved"),
  );

  const checks: Check[] = [
    { code: "institution_name_missing", ok: Boolean(spec.institution_name.trim()), label: "Institution name is set" },
    {
      code: "a2p_not_declared",
      ok: Boolean(workspace.a2p_declaration_ref),
      label: "The workspace's A2P declaration is recorded",
    },
  ];
  if (spec.campaign_type === "service") {
    checks.push({
      code: "service_needs_regulated_entity",
      ok: workspace.regulated_entity,
      label: "Service campaigns are allowed for this workspace",
      detail: "Only RBI, SEBI, IRDAI or PFRDA regulated entities and government may run them.",
    });
  }
  const platformNumber = attached.length === 0 ? platform?.number_e164 : null;
  if (attached.length === 0 && !platformNumber) {
    checks.push({
      code: "caller_id_missing",
      ok: false,
      label: "At least one caller ID is attached",
      detail: "ReachLoop's calling number is not set up yet, so the campaign needs one of your own.",
    });
  }
  if (platformNumber && platform) {
    checks.push({
      code: "caller_id_not_declared",
      ok: platform.declared,
      label: `Calls go out from ReachLoop's number ${platformNumber}, which is declared`,
      detail: platform.declared ? undefined : "Attach a declared caller ID of your own instead.",
    });
    if (!platform.any_series) {
      checks.push({
        code: "caller_id_series_mismatch",
        ok: platform.series === series,
        label: `ReachLoop's number is ${series}-series`,
        detail: platform.series === series ? undefined : "Attach a caller ID of your own instead.",
      });
    }
  }
  if (attached.length) {
    checks.push(
      {
        code: "caller_id_unknown",
        ok: attached.every(Boolean),
        label: "Every attached caller ID exists",
      },
      {
        code: "caller_id_not_declared",
        ok: attached.every((c) => !c || (c.declaration_ref && c.status === "active")),
        label: "Every attached caller ID is active and declared",
      },
      {
        code: "caller_id_series_mismatch",
        ok: attached.every((c) => !c || c.series === series),
        label: `Every attached caller ID is ${series}-series`,
      },
    );
  }
  checks.push(
    {
      code: knowledge ? "knowledge_not_approved" : "knowledge_missing",
      ok: knowledge?.status === "approved",
      label: knowledge ? `Knowledge set “${knowledge.name}” is approved` : "A knowledge set is attached and approved",
    },
    {
      code: "whatsapp_template_not_approved",
      ok: unapproved.length === 0,
      label: "Every WhatsApp template the playbook sends is approved",
      detail: unapproved.length
        ? `Waiting: ${unapproved.map((t) => `${t.name} (${t.language})`).join(", ")}`
        : undefined,
    },
  );
  return checks;
}

function FixLink({ code }: { code: string }) {
  const fix = PUBLISH_FIXES[code];
  const [, setParams] = useSearchParams();
  if (!fix) return null;
  if (fix.to.startsWith("/")) {
    return (
      <Link to={fix.to} className="text-sm font-medium whitespace-nowrap text-brand-700 hover:text-brand-800">
        {fix.where}
      </Link>
    );
  }
  return (
    <button
      type="button"
      className="text-sm font-medium whitespace-nowrap text-brand-700 hover:text-brand-800"
      onClick={() => {
        setParams((current) => {
          current.set("tab", fix.to);
          return current;
        });
      }}
    >
      {fix.where}
    </button>
  );
}

export function CampaignPublish({ campaign }: { campaign: CampaignDetail }) {
  const workspace = useWorkspace();
  const callerIds = useCallerIds();
  const platform = usePlatformCallerId();
  const knowledgeSets = useKnowledgeSets();
  const templates = useWhatsappTemplates();
  const queryClient = useQueryClient();
  const toast = useToast();
  const [confirming, setConfirming] = useState(false);
  const next = (campaign.current_version ?? 0) + 1;

  const publish = useMutation({
    mutationFn: () => api.publish(campaign.id, next),
    onSuccess: (version) => {
      queryClient.invalidateQueries({ queryKey: keys.campaign(campaign.id) });
      queryClient.invalidateQueries({ queryKey: keys.campaigns });
      toast(`Version ${version.version} published.`);
      setConfirming(false);
    },
    onError: () => setConfirming(false),
  });

  const loading =
    workspace.isLoading || callerIds.isLoading || platform.isLoading || knowledgeSets.isLoading || templates.isLoading;
  const loadError = workspace.error ?? callerIds.error ?? platform.error ?? knowledgeSets.error ?? templates.error;
  const checks =
    workspace.data && callerIds.data && platform.data && knowledgeSets.data && templates.data
      ? readinessChecks(
          campaign.draft_spec,
          workspace.data,
          callerIds.data,
          knowledgeSets.data,
          templates.data,
          platform.data,
        )
      : [];
  const failing = checks.filter((c) => !c.ok);
  const blocked = publish.error instanceof ApiError && publish.error.code === "publish_blocked" ? publish.error : null;
  const closed = campaign.status === "completed" || campaign.status === "archived";

  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_20rem]">
      <Card>
        <CardHeader
          title={`Publish version ${next}`}
          description="Publishing freezes the draft as a version no one can change. Calls always use a published version."
        />
        <CardBody>
          {loading ? (
            <Spinner label="Checking" />
          ) : loadError ? (
            <ErrorBox error={loadError} />
          ) : (
            <ul className="divide-y divide-slate-100">
              {checks.map((check) => (
                <li key={check.code + check.label} className="flex items-start gap-3 py-2.5">
                  {check.ok ? (
                    <CheckCircle2 className="mt-0.5 size-5 shrink-0 text-emerald-600" aria-label="Passes" />
                  ) : (
                    <CircleAlert className="mt-0.5 size-5 shrink-0 text-amber-600" aria-label="Needs attention" />
                  )}
                  <div className="min-w-0 flex-1">
                    <div className={check.ok ? "text-sm text-slate-600" : "text-sm font-medium text-slate-900"}>
                      {check.label}
                    </div>
                    {check.detail && !check.ok && <div className="text-xs text-slate-500">{check.detail}</div>}
                  </div>
                  {!check.ok && <FixLink code={check.code} />}
                </li>
              ))}
            </ul>
          )}

          {blocked && (
            <Notice tone="red" title="The server did not publish this version" className="mt-4">
              <ul className="mt-1 space-y-1">
                {blocked.issues.map((issue, i) => (
                  <li key={i} className="flex flex-wrap items-baseline justify-between gap-2">
                    <span>{issue.message}</span>
                    {issue.where && <FixLink code={issue.where} />}
                  </li>
                ))}
              </ul>
            </Notice>
          )}
          {publish.error && !blocked ? <ErrorBox error={publish.error} className="mt-4" /> : null}
        </CardBody>
        <div className="flex items-center justify-end gap-3 border-t border-slate-100 bg-slate-50 px-5 py-3">
          {failing.length > 0 && (
            <span className="mr-auto text-xs text-amber-700">
              {failing.length} check{failing.length === 1 ? "" : "s"} to fix
            </span>
          )}
          <Button
            variant="primary"
            icon={<Rocket className="size-4" />}
            disabled={closed || loading || failing.length > 0}
            onClick={() => {
              publish.reset();
              setConfirming(true);
            }}
          >
            Publish v{next}
          </Button>
        </div>
      </Card>

      <div className="space-y-4 text-sm text-slate-600">
        <Card>
          <CardBody className="space-y-2">
            <p>
              <strong className="text-slate-900">What gets frozen:</strong> draft revision {campaign.draft_revision},
              with its script, opening lines, outcomes, follow-ups and calling rules.
            </p>
            <p>
              {campaign.current_version
                ? `Version ${campaign.current_version} stays on record. Every call placed after publishing uses version ${next}, including calls in a run that is already going.`
                : "After publishing you can start calling from the top of this page."}
            </p>
          </CardBody>
        </Card>
      </div>

      <ConfirmDialog
        open={confirming}
        title={`Publish version ${next}?`}
        confirmLabel={`Publish v${next}`}
        loading={publish.isPending}
        onConfirm={() => publish.mutate()}
        onCancel={() => setConfirming(false)}
      >
        <p>
          Draft revision {campaign.draft_revision} of <strong>{campaign.name}</strong> becomes version {next}. A
          published version cannot be changed or deleted, and the approval is recorded with your identity.
        </p>
        {campaign.status === "running" && (
          <p className="mt-2 font-medium text-amber-800">
            The campaign is calling now: the next calls use this version straight away.
          </p>
        )}
      </ConfirmDialog>
    </div>
  );
}
