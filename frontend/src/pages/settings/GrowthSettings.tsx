// Settings for growth and savings: the counsellors who own families, the assumptions behind
// "time saved", and lead sources that bring enquiries from a website form or Meta lead ads straight
// into a campaign.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus } from "lucide-react";
import { useState, type FormEvent } from "react";
import {
  growthApi,
  growthKeys,
  useConsoleKeys,
  useCounsellors,
  useGrowthSettings,
  useLeadIntakes,
  useLeadSources,
  type GrowthSettings,
  type LeadSource,
  type LeadSourceKind,
} from "../../api/growth";
import { isForbidden, useCampaigns } from "../../api/queries";
import { ErrorBox, useToast } from "../../components/feedback";
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  Checkbox,
  Dialog,
  EmptyState,
  Field,
  Input,
  Notice,
  Select,
  Spinner,
  StatusBadge,
} from "../../components/ui";
import { formatCount, formatDateTime, formatRelative } from "../../lib/format";
import { ROLE_NAMES } from "../../lib/labels";

// --- Counsellors ----------------------------------------------------------------------------

function AddCounsellor({ open, onClose }: { open: boolean; onClose: () => void }) {
  const keys = useConsoleKeys();
  const queryClient = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState("");
  const [keyId, setKeyId] = useState("");
  const create = useMutation({
    mutationFn: () => growthApi.createCounsellor({ name: name.trim(), api_key_id: keyId || null }),
    onSuccess: () => {
      toast(`${name.trim()} added.`);
      onClose();
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: growthKeys.counsellors }),
  });
  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Add a counsellor"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form="new-counsellor" loading={create.isPending}>
            Add
          </Button>
        </>
      }
    >
      <form id="new-counsellor" onSubmit={submit} className="space-y-4">
        <Field label="Name" htmlFor="counsellor-name">
          <Input id="counsellor-name" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} required />
        </Field>
        <Field
          label="Console key"
          htmlFor="counsellor-key"
          hint="The key they sign in with, so Tasks opens on their own. Optional."
        >
          <Select id="counsellor-key" value={keyId} onChange={(e) => setKeyId(e.target.value)}>
            <option value="">None</option>
            {keys.data?.map((k) => (
              <option key={k.id} value={k.id}>
                {k.name} ({ROLE_NAMES[k.role] ?? k.role}, {k.key_prefix}…)
              </option>
            ))}
          </Select>
        </Field>
        {create.error ? <ErrorBox error={create.error} /> : null}
      </form>
    </Dialog>
  );
}

export function CounsellorsCard() {
  const counsellors = useCounsellors();
  const keys = useConsoleKeys();
  const queryClient = useQueryClient();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const update = useMutation({
    mutationFn: ({ id, body }: { id: string; body: { active?: boolean; api_key_id?: string | null } }) =>
      growthApi.updateCounsellor(id, body),
    onSuccess: (c, { body }) =>
      toast(
        body.active === false
          ? `${c.name} is inactive. Their families and open tasks are unassigned.`
          : body.active
            ? `${c.name} is active again.`
            : "Console key updated.",
      ),
    onError: (error) => toast(error.message, "error"),
    onSettled: () => queryClient.invalidateQueries({ queryKey: growthKeys.counsellors }),
  });
  const keyName = (id: string | null) => keys.data?.find((k) => k.id === id)?.name;

  return (
    <Card>
      <CardHeader
        title="Counsellors"
        description="Each family belongs to one counsellor, and their tasks go to that counsellor. A new hot lead goes to whoever has the fewest open tasks."
        actions={
          <Button size="sm" variant="primary" icon={<Plus className="size-3.5" />} onClick={() => setOpen(true)}>
            Add counsellor
          </Button>
        }
      />
      {counsellors.isLoading ? (
        <Spinner />
      ) : counsellors.error ? (
        <CardBody>
          <ErrorBox error={counsellors.error} />
        </CardBody>
      ) : counsellors.data?.length ? (
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                <th>Name</th>
                <th className="text-right">Families</th>
                <th className="text-right">Open tasks</th>
                <th>Console key</th>
                <th>
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {counsellors.data.map((c) => (
                <tr key={c.id}>
                  <td className="font-medium text-ink">
                    {c.name}
                    {c.active ? null : <span className="ml-2 text-xs font-normal text-muted">inactive</span>}
                  </td>
                  <td className="text-right tabular-nums">{formatCount(c.families)}</td>
                  <td className="text-right tabular-nums">{formatCount(c.open_tasks)}</td>
                  <td>
                    {isForbidden(keys.error) ? (
                      (keyName(c.api_key_id) ?? (c.api_key_id ? "Linked" : "None"))
                    ) : (
                      <Select
                        aria-label={`Console key for ${c.name}`}
                        value={c.api_key_id ?? ""}
                        className="w-56 py-1"
                        onChange={(e) => update.mutate({ id: c.id, body: { api_key_id: e.target.value || null } })}
                      >
                        <option value="">None</option>
                        {keys.data?.map((k) => (
                          <option key={k.id} value={k.id}>
                            {k.name} ({ROLE_NAMES[k.role] ?? k.role})
                          </option>
                        ))}
                      </Select>
                    )}
                  </td>
                  <td className="text-right">
                    <Button
                      size="sm"
                      variant="ghost"
                      loading={update.isPending && update.variables?.id === c.id && "active" in update.variables.body}
                      onClick={() => update.mutate({ id: c.id, body: { active: !c.active } })}
                    >
                      {c.active ? "Deactivate" : "Reactivate"}
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState title="No counsellors yet">
          Without counsellors every task is shared; add them so each hot lead has an owner.
        </EmptyState>
      )}
      <AddCounsellor key={String(open)} open={open} onClose={() => setOpen(false)} />
    </Card>
  );
}

// --- Assumptions behind the value report -------------------------------------------------------

export function GrowthAssumptions() {
  const settings = useGrowthSettings();
  if (settings.isLoading) return <Spinner />;
  if (settings.error) return <ErrorBox error={settings.error} />;
  return <AssumptionsForm key={JSON.stringify(settings.data)} initial={settings.data!} />;
}

function AssumptionsForm({ initial }: { initial: GrowthSettings }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState(initial);
  const save = useMutation({
    mutationFn: () => growthApi.putGrowthSettings(form),
    onSuccess: () => toast("Saved. The value report uses the new figures."),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: growthKeys.growthSettings });
      queryClient.invalidateQueries({ queryKey: growthKeys.insights });
    },
  });
  const number = (key: keyof GrowthSettings) => (e: { target: { value: string } }) =>
    setForm((f) => ({ ...f, [key]: e.target.value === "" ? null : Number(e.target.value) }));
  const changed = JSON.stringify(form) !== JSON.stringify(initial);

  return (
    <Card>
      <CardHeader
        title="How value is counted"
        description="The Insights value report turns the calls and chats into counsellor hours with these figures. Change them to match your team."
      />
      <CardBody>
        <form
          className="space-y-4"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <div className="grid gap-4 sm:grid-cols-3">
            <Field label="Minutes a counsellor spends per answered call" htmlFor="g-call">
              <Input
                id="g-call"
                type="number"
                min={0}
                max={60}
                step={0.5}
                value={form.minutes_per_connected_call}
                onChange={number("minutes_per_connected_call")}
                required
              />
            </Field>
            <Field label="Minutes per unanswered dial" htmlFor="g-dial">
              <Input
                id="g-dial"
                type="number"
                min={0}
                max={10}
                step={0.5}
                value={form.minutes_per_unanswered_dial}
                onChange={number("minutes_per_unanswered_dial")}
                required
              />
            </Field>
            <Field label="Minutes per WhatsApp conversation" htmlFor="g-chat">
              <Input
                id="g-chat"
                type="number"
                min={0}
                max={60}
                step={0.5}
                value={form.minutes_per_whatsapp_conversation}
                onChange={number("minutes_per_whatsapp_conversation")}
                required
              />
            </Field>
            <Field label="What a counsellor hour costs (₹)" htmlFor="g-hour">
              <Input
                id="g-hour"
                type="number"
                min={0}
                step={10}
                value={form.counsellor_hourly_cost_inr}
                onChange={number("counsellor_hourly_cost_inr")}
                required
              />
            </Field>
            <Field
              label="Cost per admission before ReachLoop (₹)"
              htmlFor="g-base"
              hint="Counsellors and ads, if you know it."
            >
              <Input
                id="g-base"
                type="number"
                min={0}
                step={100}
                value={form.baseline_cost_per_admission_inr ?? ""}
                onChange={number("baseline_cost_per_admission_inr")}
              />
            </Field>
            <Field
              label="Average first-year fee (₹)"
              htmlFor="g-fee"
              hint="What one admission brings in during its first year. Campaign results show the return against spend."
            >
              <Input
                id="g-fee"
                type="number"
                min={0}
                step={1000}
                value={form.average_first_year_fee_inr ?? ""}
                onChange={number("average_first_year_fee_inr")}
              />
            </Field>
          </div>
          <Checkbox
            checked={form.auto_assign_hot_leads}
            onChange={(e) => setForm((f) => ({ ...f, auto_assign_hot_leads: e.target.checked }))}
            label="Give each new hot lead to the counsellor with the fewest open tasks"
          />
          {save.error ? <ErrorBox error={save.error} /> : null}
          <Button type="submit" variant="primary" disabled={!changed} loading={save.isPending}>
            Save
          </Button>
        </form>
      </CardBody>
    </Card>
  );
}

// --- Lead sources ---------------------------------------------------------------------------

function TokenReveal({ source, onDone }: { source: LeadSource; onDone: () => void }) {
  const origin = typeof window === "undefined" ? "" : window.location.origin;
  const example = `curl -X POST ${origin}/v1/leads \\
  -H "Authorization: Bearer ${source.token}" \\
  -H "Content-Type: application/json" \\
  -d '{"phone": "+91 98100 00099", "name": "Parent name", "student_name": "Student",
       "fields": {"Grade or course of interest": "Grade 3"}, "whatsapp_opt_in": true,
       "external_id": "your-form-entry-id"}'`;
  return (
    <Dialog
      open
      onClose={onDone}
      title="Copy the token now"
      wide
      footer={
        <Button variant="primary" onClick={onDone}>
          I have copied it
        </Button>
      }
    >
      <div className="space-y-4 text-sm">
        <Notice tone="amber">
          This is the only time the token is shown. Keep it on your website's server, never in a page.
        </Notice>
        <Field label="Token" htmlFor="lead-token">
          <Input
            id="lead-token"
            readOnly
            value={source.token ?? ""}
            className="font-mono"
            onFocus={(e) => e.target.select()}
          />
        </Field>
        {source.kind === "webhook" ? (
          <>
            <p className="text-ink-2">Send each enquiry from your form's server like this:</p>
            <pre className="overflow-x-auto rounded-control bg-paper-3 p-3 text-xs">{example}</pre>
            <p className="text-xs text-muted">
              A resend with the same external_id is ignored. The enquiry is added to the campaign and called first, at
              the next calling time (calls go out 09:00–21:00 IST only).
            </p>
          </>
        ) : (
          <p className="text-ink-2">
            In your Meta app, subscribe the page to the <span className="font-mono">leadgen</span> webhook at{" "}
            <span className="font-mono">{origin}/v1/webhooks/meta-leads</span>. ReachLoop reads each new lead with the
            page token you gave.
          </p>
        )}
      </div>
    </Dialog>
  );
}

function AddLeadSource({
  open,
  onClose,
  onCreated,
}: {
  open: boolean;
  onClose: () => void;
  onCreated: (s: LeadSource) => void;
}) {
  const campaigns = useCampaigns();
  const queryClient = useQueryClient();
  const [campaignId, setCampaignId] = useState("");
  const [name, setName] = useState("Website enquiry form");
  const [kind, setKind] = useState<LeadSourceKind>("webhook");
  const [pageId, setPageId] = useState("");
  const [formIds, setFormIds] = useState("");
  const [pageToken, setPageToken] = useState("");
  const create = useMutation({
    mutationFn: () =>
      growthApi.createLeadSource({
        campaign_id: campaignId,
        name: name.trim(),
        kind,
        meta_page_id: kind === "meta_lead_ads" ? pageId.trim() : null,
        meta_form_ids:
          kind === "meta_lead_ads"
            ? formIds
                .split(/[\s,]+/)
                .map((f) => f.trim())
                .filter(Boolean)
            : [],
        meta_access_token: kind === "meta_lead_ads" ? pageToken.trim() : null,
      }),
    onSuccess: (source) => {
      onCreated(source);
      onClose();
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: growthKeys.leadSources }),
  });
  const openCampaigns = (campaigns.data ?? []).filter((c) => c.status !== "completed" && c.status !== "archived");
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Add a lead source"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form="new-source" loading={create.isPending}>
            Add
          </Button>
        </>
      }
    >
      <form
        id="new-source"
        className="space-y-4"
        onSubmit={(e) => {
          e.preventDefault();
          create.mutate();
        }}
      >
        <Field label="Enquiries go to" htmlFor="source-campaign">
          <Select id="source-campaign" value={campaignId} onChange={(e) => setCampaignId(e.target.value)} required>
            <option value="">Choose a campaign</option>
            {openCampaigns.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Name" htmlFor="source-name">
          <Input id="source-name" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} required />
        </Field>
        <Field label="Kind" htmlFor="source-kind">
          <Select id="source-kind" value={kind} onChange={(e) => setKind(e.target.value as LeadSourceKind)}>
            <option value="webhook">Website form (your server posts each enquiry)</option>
            <option value="meta_lead_ads">Meta lead ads (Facebook and Instagram)</option>
          </Select>
        </Field>
        {kind === "meta_lead_ads" ? (
          <>
            <Field label="Facebook page ID" htmlFor="source-page">
              <Input
                id="source-page"
                value={pageId}
                inputMode="numeric"
                onChange={(e) => setPageId(e.target.value)}
                required
              />
            </Field>
            <Field label="Lead form IDs" htmlFor="source-forms" hint="Leave empty to take every form on the page.">
              <Input id="source-forms" value={formIds} onChange={(e) => setFormIds(e.target.value)} />
            </Field>
            <Field
              label="Page access token"
              htmlFor="source-token"
              hint="Stored encrypted; used only to read new leads."
            >
              <Input
                id="source-token"
                type="password"
                value={pageToken}
                onChange={(e) => setPageToken(e.target.value)}
                required
                autoComplete="off"
              />
            </Field>
          </>
        ) : null}
        {create.error ? <ErrorBox error={create.error} /> : null}
      </form>
    </Dialog>
  );
}

export function LeadSources() {
  const sources = useLeadSources();
  const campaigns = useCampaigns();
  const [showIntakes, setShowIntakes] = useState(false);
  const intakes = useLeadIntakes(showIntakes);
  const queryClient = useQueryClient();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [revealed, setRevealed] = useState<LeadSource | null>(null);
  const update = useMutation({
    mutationFn: ({ id, body }: { id: string; body: { status?: "active" | "disabled"; rotate_token?: boolean } }) =>
      growthApi.updateLeadSource(id, body),
    onSuccess: (source, { body }) => {
      if (body.rotate_token) setRevealed(source);
      else toast(source.status === "active" ? "Source turned on." : "Source turned off; it takes no enquiries.");
    },
    onError: (error) => toast(error.message, "error"),
    onSettled: () => queryClient.invalidateQueries({ queryKey: growthKeys.leadSources }),
  });
  const campaignName = (id: string) => campaigns.data?.find((c) => c.id === id)?.name ?? "Campaign";

  if (isForbidden(sources.error)) {
    return (
      <Notice tone="amber" title="Not available for your role">
        Lead sources need the campaign manager, admin or owner role.
      </Notice>
    );
  }
  return (
    <div className="space-y-6">
      <Card>
        <CardHeader
          title="Lead sources"
          description="A new enquiry is worth most in its first hour. Connect your website form or Meta lead ads, and each enquiry joins a campaign and is called first, at the next calling time."
          actions={
            <Button size="sm" variant="primary" icon={<Plus className="size-3.5" />} onClick={() => setOpen(true)}>
              Add lead source
            </Button>
          }
        />
        {sources.isLoading ? (
          <Spinner />
        ) : sources.error ? (
          <CardBody>
            <ErrorBox error={sources.error} />
          </CardBody>
        ) : sources.data?.length ? (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>Source</th>
                  <th>Campaign</th>
                  <th className="text-right">Enquiries</th>
                  <th>Last one</th>
                  <th>Status</th>
                  <th>
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {sources.data.map((s) => (
                  <tr key={s.id}>
                    <td>
                      <div className="font-medium text-ink">{s.name}</div>
                      <div className="text-xs text-muted">
                        {s.kind === "webhook" ? "Website form" : `Meta page ${s.meta_page_id}`} ·{" "}
                        <span className="font-mono">{s.token_prefix}…</span>
                      </div>
                    </td>
                    <td>{campaignName(s.campaign_id)}</td>
                    <td className="text-right tabular-nums">{formatCount(s.lead_count)}</td>
                    <td className="text-muted">{s.last_lead_at ? formatRelative(s.last_lead_at) : "None"}</td>
                    <td>
                      <StatusBadge status={s.status} label={s.status === "active" ? "On" : "Off"} />
                    </td>
                    <td className="text-right whitespace-nowrap">
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => update.mutate({ id: s.id, body: { rotate_token: true } })}
                      >
                        New token
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() =>
                          update.mutate({ id: s.id, body: { status: s.status === "active" ? "disabled" : "active" } })
                        }
                      >
                        {s.status === "active" ? "Turn off" : "Turn on"}
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState title="No lead sources yet">
            Enquiries now arrive in spreadsheets, often days later. A lead source sends each one the moment it is made.
          </EmptyState>
        )}
      </Card>
      <Card>
        <CardHeader
          title="Recent enquiries received"
          actions={<Checkbox checked={showIntakes} onChange={(e) => setShowIntakes(e.target.checked)} label="Show" />}
        />
        {showIntakes ? (
          intakes.isLoading ? (
            <Spinner />
          ) : intakes.data?.length ? (
            <div className="overflow-x-auto">
              <table className="table">
                <thead>
                  <tr>
                    <th>Received</th>
                    <th>Status</th>
                    <th>Note</th>
                  </tr>
                </thead>
                <tbody>
                  {intakes.data.map((i) => (
                    <tr key={i.id}>
                      <td>{formatDateTime(i.received_at)}</td>
                      <td>
                        <StatusBadge status={i.status === "accepted" ? "approved" : "rejected"} label={i.status} />
                      </td>
                      <td className="text-xs text-muted">{i.error ?? (i.contact_id ? "Added to the campaign" : "")}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState title="Nothing received yet" />
          )
        ) : null}
      </Card>
      <AddLeadSource key={String(open)} open={open} onClose={() => setOpen(false)} onCreated={setRevealed} />
      {revealed ? <TokenReveal source={revealed} onDone={() => setRevealed(null)} /> : null}
    </div>
  );
}
