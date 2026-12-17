// Bring people the workspace already knows into this campaign: last year's warm leads, families
// lost on fees for a scholarship drive, everyone who never came for a visit. No new upload, and no
// new list to buy. People who opted out, numbers known to be dead and people already in the
// campaign are left out by the server.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { UserPlus } from "lucide-react";
import { useState } from "react";
import {
  growthApi,
  LOST_REASONS,
  STAGE_LABELS,
  TIER_LABELS,
  type LostReason,
  type PeopleFilter,
} from "../../api/growth";
import { keys, useCampaigns } from "../../api/queries";
import type { AdmissionStage, CampaignDetail, LeadTier } from "../../api/types";
import { ErrorBox, useToast } from "../../components/feedback";
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  Checkbox,
  Dialog,
  Field,
  Input,
  Notice,
  Select,
} from "../../components/ui";
import { formatCount } from "../../lib/format";

function toggle<T>(list: T[] | undefined, value: T, on: boolean): T[] {
  const rest = (list ?? []).filter((v) => v !== value);
  return on ? [...rest, value] : rest;
}

function AddPeopleDialog({
  campaign,
  open,
  onClose,
}: {
  campaign: CampaignDetail;
  open: boolean;
  onClose: () => void;
}) {
  const campaigns = useCampaigns();
  const queryClient = useQueryClient();
  const toast = useToast();
  const [filter, setFilter] = useState<PeopleFilter>({ lead_tiers: [], admission_stages: [], lost_reasons: [] });
  const preview = useMutation({ mutationFn: () => growthApi.addPeople(campaign.id, filter, true) });
  const add = useMutation({
    mutationFn: () => growthApi.addPeople(campaign.id, filter, false),
    onSuccess: (r) => {
      toast(`${formatCount(r.added)} people added to ${campaign.name}.`);
      queryClient.invalidateQueries({ queryKey: keys.campaign(campaign.id) });
      queryClient.invalidateQueries({ queryKey: keys.contactLists });
      queryClient.invalidateQueries({ queryKey: keys.campaignImports(campaign.id) });
      onClose();
    },
  });
  const change = (next: Partial<PeopleFilter>) => {
    preview.reset();
    add.reset();
    setFilter((f) => ({ ...f, ...next }));
  };
  const others = (campaigns.data ?? []).filter((c) => c.id !== campaign.id);
  const matched = preview.data?.matched;

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Add people you already know"
      wide
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button loading={preview.isPending} onClick={() => preview.mutate()}>
            Count them
          </Button>
          <Button variant="primary" disabled={!matched} loading={add.isPending} onClick={() => add.mutate()}>
            {matched ? `Add ${formatCount(matched)}` : "Add"}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <Field label="From" htmlFor="people-from">
          <Select
            id="people-from"
            value={filter.from_campaign_id ?? ""}
            onChange={(e) => change({ from_campaign_id: e.target.value || null })}
          >
            <option value="">Any campaign in this workspace</option>
            {others.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </Select>
        </Field>
        <fieldset>
          <legend className="mb-1 text-sm font-medium text-ink-2">Lead</legend>
          <div className="flex flex-wrap gap-4">
            {(Object.keys(TIER_LABELS) as LeadTier[]).map((t) => (
              <Checkbox
                key={t}
                label={TIER_LABELS[t]}
                checked={filter.lead_tiers?.includes(t) ?? false}
                onChange={(e) => change({ lead_tiers: toggle(filter.lead_tiers, t, e.target.checked) })}
              />
            ))}
          </div>
        </fieldset>
        <fieldset>
          <legend className="mb-1 text-sm font-medium text-ink-2">Admission</legend>
          <div className="flex flex-wrap gap-4">
            {(["none", ...Object.keys(STAGE_LABELS)] as (AdmissionStage | "none")[]).map((s) => (
              <Checkbox
                key={s}
                label={s === "none" ? "Nothing recorded" : STAGE_LABELS[s]}
                checked={filter.admission_stages?.includes(s) ?? false}
                onChange={(e) => change({ admission_stages: toggle(filter.admission_stages, s, e.target.checked) })}
              />
            ))}
          </div>
        </fieldset>
        {filter.admission_stages?.includes("lost") && (
          <fieldset>
            <legend className="mb-1 text-sm font-medium text-ink-2">Lost because</legend>
            <div className="flex flex-wrap gap-4">
              {(Object.keys(LOST_REASONS) as LostReason[]).map((r) => (
                <Checkbox
                  key={r}
                  label={LOST_REASONS[r]}
                  checked={filter.lost_reasons?.includes(r) ?? false}
                  onChange={(e) => change({ lost_reasons: toggle(filter.lost_reasons, r, e.target.checked) })}
                />
              ))}
            </div>
          </fieldset>
        )}
        <div className="grid gap-4 sm:grid-cols-2">
          <Checkbox
            label="Never came for a visit"
            checked={filter.never_visited ?? false}
            onChange={(e) => change({ never_visited: e.target.checked })}
          />
          <Field label="Lead score at least" htmlFor="people-score" hint="0–100. Leave empty for any.">
            <Input
              id="people-score"
              type="number"
              min={0}
              max={100}
              value={filter.min_score ?? ""}
              onChange={(e) => change({ min_score: e.target.value === "" ? null : Number(e.target.value) })}
            />
          </Field>
        </div>
        {matched != null && (
          <Notice tone={matched ? "blue" : "amber"}>
            {matched
              ? `${formatCount(matched)} people match. People who opted out, dead numbers and people already here are left out.`
              : "No one matches. Widen the filters."}
          </Notice>
        )}
        <p className="text-xs text-muted">
          A promotional call needs an enquiry in the last 7 days or the person's consent. For older lists, use a
          campaign that opens on WhatsApp and calls only people who ask (the Reactivation template does this).
        </p>
        {preview.error ? <ErrorBox error={preview.error} /> : null}
        {add.error ? <ErrorBox error={add.error} /> : null}
      </div>
    </Dialog>
  );
}

export function AddPeople({ campaign }: { campaign: CampaignDetail }) {
  const [open, setOpen] = useState(false);
  if (campaign.status === "completed" || campaign.status === "archived") return null;
  return (
    <Card>
      <CardHeader
        title="People from earlier campaigns"
        description="Bring back warm leads, families lost on fees, or everyone who never visited, without uploading a sheet."
        actions={
          <Button size="sm" icon={<UserPlus className="size-3.5" />} onClick={() => setOpen(true)}>
            Add people
          </Button>
        }
      />
      <CardBody>
        <p className="text-sm text-ink-2">
          Each person keeps one journey, so the earlier calls, chats and visits stay in view.
        </p>
      </CardBody>
      <AddPeopleDialog key={String(open)} campaign={campaign} open={open} onClose={() => setOpen(false)} />
    </Card>
  );
}
