import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Pause, Play, Square } from "lucide-react";
import { useState } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import { api } from "../../api/endpoints";
import { keys, useCampaign, useRuns } from "../../api/queries";
import type { CampaignDetail as Campaign, CampaignRun } from "../../api/types";
import { ErrorBox, useToast } from "../../components/feedback";
import {
  Badge,
  Button,
  ConfirmDialog,
  Field,
  Input,
  Notice,
  PageHeader,
  Spinner,
  StatusBadge,
  Tabs,
} from "../../components/ui";
import { formatDateTime, humanize } from "../../lib/format";
import { CampaignHistory } from "./CampaignHistory";
import { CampaignPhone } from "./CampaignPhone";
import { CampaignPublish } from "./CampaignPublish";
import { CampaignResults } from "./CampaignResults";
import { CampaignSetup } from "./CampaignSetup";
import { AddPeople } from "./AddPeople";
import { ContactImport } from "./ContactImport";

type Tab = "results" | "setup" | "contacts" | "publish" | "phone" | "history";

const TABS: { key: Tab; label: string }[] = [
  { key: "results", label: "Results" },
  { key: "setup", label: "Setup" },
  { key: "contacts", label: "Contacts" },
  { key: "publish", label: "Publish" },
  { key: "phone", label: "Phone" },
  { key: "history", label: "History" },
];

type RunAction = "start" | "pause" | "resume" | "stop";

function RunControls({ campaign, active }: { campaign: Campaign; active: CampaignRun | undefined }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [confirm, setConfirm] = useState<RunAction | null>(null);
  const [reason, setReason] = useState("");

  const change = useMutation({
    mutationFn: (action: RunAction) =>
      action === "start" ? api.startRun(campaign.id) : api.changeRun(campaign.id, action, reason.trim() || undefined),
    onSuccess: (_, action) => {
      queryClient.invalidateQueries({ queryKey: keys.campaign(campaign.id) });
      queryClient.invalidateQueries({ queryKey: keys.campaigns });
      toast(
        { start: "Calling started.", pause: "Calling paused.", resume: "Calling resumed.", stop: "Run stopped." }[
          action
        ],
      );
      setConfirm(null);
      setReason("");
    },
  });

  const open = (action: RunAction) => {
    change.reset();
    setConfirm(action);
  };

  if (!campaign.current_version) return null;
  return (
    <>
      {!active && (
        <Button variant="primary" icon={<Play className="size-4" />} onClick={() => open("start")}>
          Start calling
        </Button>
      )}
      {active?.status === "running" && (
        <Button icon={<Pause className="size-4" />} onClick={() => open("pause")}>
          Pause
        </Button>
      )}
      {active?.status === "paused" && (
        <Button variant="primary" icon={<Play className="size-4" />} onClick={() => open("resume")}>
          Resume
        </Button>
      )}
      {active && (
        <Button variant="ghost" icon={<Square className="size-4" />} onClick={() => open("stop")}>
          Stop
        </Button>
      )}

      <ConfirmDialog
        open={confirm === "start"}
        title="Start calling?"
        confirmLabel="Start calling"
        loading={change.isPending}
        onConfirm={() => change.mutate("start")}
        onCancel={() => setConfirm(null)}
      >
        <p>
          The agent will start calling the contacts in <strong>{campaign.name}</strong> using published version{" "}
          <strong>v{campaign.current_version}</strong>, inside the campaign’s calling window. Each call is charged to
          your prepaid credit.
        </p>
        <p className="mt-2 text-muted">This is the approval step: it is recorded with your API key’s identity.</p>
        {change.error ? <ErrorBox error={change.error} title="Calling did not start" className="mt-3" /> : null}
      </ConfirmDialog>

      <ConfirmDialog
        open={confirm === "pause"}
        title="Pause calling?"
        confirmLabel="Pause"
        loading={change.isPending}
        onConfirm={() => change.mutate("pause")}
        onCancel={() => setConfirm(null)}
      >
        <p>No new calls start. Calls in progress finish normally, and follow-ups after them still run.</p>
        <Field label="Reason (optional)" htmlFor="pause-reason" className="mt-3">
          <Input
            id="pause-reason"
            value={reason}
            maxLength={200}
            onChange={(e) => setReason(e.target.value)}
            placeholder="Waiting for new visit slots"
          />
        </Field>
        {change.error ? <ErrorBox error={change.error} className="mt-3" /> : null}
      </ConfirmDialog>

      <ConfirmDialog
        open={confirm === "resume"}
        title="Resume calling?"
        confirmLabel="Resume"
        loading={change.isPending}
        onConfirm={() => change.mutate("resume")}
        onCancel={() => setConfirm(null)}
      >
        <p>Calling restarts with the same version after the readiness checks pass again.</p>
        {change.error ? <ErrorBox error={change.error} title="Calling did not resume" className="mt-3" /> : null}
      </ConfirmDialog>

      <ConfirmDialog
        open={confirm === "stop"}
        title="Stop this run?"
        confirmLabel="Stop run"
        danger
        loading={change.isPending}
        onConfirm={() => change.mutate("stop")}
        onCancel={() => setConfirm(null)}
      >
        <p>
          The run ends and no new calls start. Calls in progress finish normally. Contacts not reached yet stay in the
          campaign, and you can start a new run later.
        </p>
        {change.error ? <ErrorBox error={change.error} className="mt-3" /> : null}
      </ConfirmDialog>
    </>
  );
}

export function CampaignDetail() {
  const { campaignId = "" } = useParams();
  const [params, setParams] = useSearchParams();
  const tab = (TABS.some((t) => t.key === params.get("tab")) ? params.get("tab") : "results") as Tab;
  const campaign = useCampaign(campaignId);
  const live = campaign.data?.status === "running" || campaign.data?.status === "paused";
  const runs = useRuns(campaignId, live);
  const active = runs.data?.find((r) => r.status === "running" || r.status === "paused");

  if (campaign.isLoading) return <Spinner />;
  if (campaign.error || !campaign.data) return <ErrorBox error={campaign.error} />;
  const c = campaign.data;

  return (
    <>
      <PageHeader
        documentTitle={c.name}
        eyebrow={
          <Link to="/campaigns" className="hover:text-ink-2">
            Campaigns
          </Link>
        }
        title={
          <span className="flex flex-wrap items-center gap-3">
            {c.name}
            <StatusBadge status={c.status} />
            {c.current_version ? <Badge tone="blue">v{c.current_version} live</Badge> : null}
          </span>
        }
        description={
          <span className="flex flex-wrap gap-x-5 gap-y-1">
            <span>{humanize(c.campaign_type)}</span>
            <span>
              {humanize(c.template_key)} template v{c.template_version}
            </span>
            <span>Draft revision {c.draft_revision}</span>
          </span>
        }
        actions={<RunControls campaign={c} active={active} />}
      />

      {active?.status === "paused" && (
        <Notice tone="amber" title="Calling is paused" className="mb-6">
          Paused {formatDateTime(active.paused_at)}
          {active.pause_reason ? ` · ${humanize(active.pause_reason)}` : ""}.
        </Notice>
      )}

      <Tabs
        label="Campaign sections"
        tabs={TABS}
        value={tab}
        onChange={(key) =>
          setParams(
            (current) => {
              current.set("tab", key);
              return current;
            },
            { replace: true },
          )
        }
      >
        {tab === "results" && <CampaignResults campaign={c} live={live} />}
        {tab === "setup" && <CampaignSetup campaign={c} />}
        {tab === "contacts" && (
          <div className="space-y-6">
            <AddPeople campaign={c} />
            <ContactImport campaign={c} />
          </div>
        )}
        {tab === "publish" && <CampaignPublish campaign={c} />}
        {tab === "phone" && <CampaignPhone campaign={c} />}
        {tab === "history" && <CampaignHistory campaign={c} runs={runs.data} runsError={runs.error} />}
      </Tabs>
    </>
  );
}
