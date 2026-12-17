import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Plus, RefreshCw, ShieldOff } from "lucide-react";
import { useState, type FormEvent } from "react";
import { useSearchParams } from "react-router";
import { api } from "../api/endpoints";
import {
  keys,
  LIST_LIMITS,
  useCallerIds,
  useCredits,
  usePlatformCallerId,
  useWhatsappNumber,
  useWhatsappTemplates,
  useWorkspace,
} from "../api/queries";
import type { OptOutIn, TemplateStatus, WhatsAppAccountIn, WhatsAppTemplateRecord } from "../api/types";
import { ErrorBox, useToast } from "../components/feedback";
import { MessageLibrary, WhatsAppDetails } from "../components/WhatsAppMessages";
import { CounsellorsCard, GrowthAssumptions, LeadSources } from "./settings/GrowthSettings";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  ConfirmDialog,
  Dialog,
  EmptyState,
  Field,
  Input,
  Notice,
  PageHeader,
  Select,
  Spinner,
  Stat,
  StatRow,
  StatusBadge,
  Tabs,
} from "../components/ui";
import { formatDate, formatDateTime, formatInr, humanize } from "../lib/format";
import { DataSharing } from "./DataSharing";
import { LANGUAGE_CODES, languageName } from "../lib/labels";

type Tab = "compliance" | "whatsapp" | "growth" | "leads" | "opt-outs" | "data-sharing" | "credits";
const TABS: { key: Tab; label: string }[] = [
  { key: "compliance", label: "Compliance" },
  { key: "whatsapp", label: "WhatsApp" },
  { key: "growth", label: "Counsellors and value" },
  { key: "leads", label: "Lead sources" },
  { key: "opt-outs", label: "Opt-outs" },
  { key: "data-sharing", label: "Data sharing" },
  { key: "credits", label: "Credits" },
];

// --- Compliance: A2P declaration and caller IDs -----------------------------------------------

function A2pDeclaration() {
  const workspace = useWorkspace();
  const queryClient = useQueryClient();
  const toast = useToast();
  const [value, setValue] = useState<string | null>(null);
  const current = workspace.data?.a2p_declaration_ref ?? "";
  const shown = value ?? current;
  const save = useMutation({
    mutationFn: () => api.updateWorkspace({ a2p_declaration_ref: shown.trim() || null }),
    onSuccess: (updated) => {
      queryClient.setQueryData(keys.workspace, updated);
      setValue(null);
      toast("A2P declaration saved.");
    },
  });
  if (workspace.isLoading) return <Spinner />;
  if (workspace.error) return <ErrorBox error={workspace.error} />;
  const w = workspace.data!;
  return (
    <Card>
      <CardHeader title="Workspace" />
      <CardBody className="space-y-4">
        <dl className="grid grid-cols-2 gap-4 text-sm sm:grid-cols-3">
          <div>
            <dt className="text-xs text-muted">Name</dt>
            <dd className="font-medium">{w.name}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted">Plan</dt>
            <dd className="capitalize">{w.plan}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted">Regulated entity</dt>
            <dd>{w.regulated_entity ? "Yes: service campaigns allowed" : "No: promotional campaigns only"}</dd>
          </div>
        </dl>
        <form
          className="flex flex-wrap items-end gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate();
          }}
        >
          <Field
            label="A2P declaration reference"
            htmlFor="a2p"
            className="min-w-72 flex-1"
            hint="The operator's reference for your registration as a sender of commercial calls. Publishing needs it."
          >
            <Input
              id="a2p"
              value={shown}
              maxLength={200}
              onChange={(e) => setValue(e.target.value)}
              placeholder="A2P-2026-…"
            />
          </Field>
          <Button type="submit" variant="primary" loading={save.isPending} disabled={shown === current}>
            Save
          </Button>
        </form>
        {save.error ? <ErrorBox error={save.error} /> : null}
      </CardBody>
    </Card>
  );
}

function RegisterCallerId({ open, onClose }: { open: boolean; onClose: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [number, setNumber] = useState("");
  const [series, setSeries] = useState<"140" | "1600">("140");
  const [trunk, setTrunk] = useState("");
  const [declaration, setDeclaration] = useState("");
  const [declaredOn, setDeclaredOn] = useState("");
  const register = useMutation({
    mutationFn: () =>
      api.registerCallerId({
        number: number.trim(),
        series,
        trunk_ref: trunk.trim() || null,
        declaration_ref: declaration.trim() || null,
        declared_at: declaredOn ? `${declaredOn}T00:00:00+05:30` : null,
      }),
    onSuccess: (caller) => {
      queryClient.invalidateQueries({ queryKey: keys.callerIds });
      toast(`${caller.number_e164} registered.`);
      onClose();
    },
  });
  function submit(event: FormEvent) {
    event.preventDefault();
    register.mutate();
  }
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Register a caller ID"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" form="caller-id" variant="primary" loading={register.isPending}>
            Register
          </Button>
        </>
      }
    >
      <form id="caller-id" onSubmit={submit} className="grid gap-4 sm:grid-cols-2">
        <Field label="Number" htmlFor="caller-number" hint="As the operator allotted it.">
          <Input
            id="caller-number"
            value={number}
            maxLength={30}
            onChange={(e) => setNumber(e.target.value)}
            placeholder="140XXXXXXX"
            required
          />
        </Field>
        <Field label="Series" htmlFor="caller-series">
          <Select id="caller-series" value={series} onChange={(e) => setSeries(e.target.value as "140" | "1600")}>
            <option value="140">140 (promotional)</option>
            <option value="1600">1600 (service)</option>
          </Select>
        </Field>
        <Field label="Declaration reference" htmlFor="caller-declaration" hint="Needed before calls can use it.">
          <Input
            id="caller-declaration"
            value={declaration}
            maxLength={200}
            onChange={(e) => setDeclaration(e.target.value)}
          />
        </Field>
        <Field label="Declared on" htmlFor="caller-declared">
          <Input id="caller-declared" type="date" value={declaredOn} onChange={(e) => setDeclaredOn(e.target.value)} />
        </Field>
        <Field
          label="SIP trunk"
          htmlFor="caller-trunk"
          hint="Optional: which trunk carries it."
          className="sm:col-span-2"
        >
          <Input id="caller-trunk" value={trunk} maxLength={100} onChange={(e) => setTrunk(e.target.value)} />
        </Field>
        {register.error ? <ErrorBox error={register.error} className="sm:col-span-2" /> : null}
      </form>
    </Dialog>
  );
}

function PlatformCallerNotice() {
  const platform = usePlatformCallerId();
  if (!platform.data) return null;
  const p = platform.data;
  if (!p.number_e164) {
    return (
      <Notice tone="amber">
        ReachLoop&apos;s own calling number is not set up yet, so register a number of your own to make calls.
      </Notice>
    );
  }
  const ready = p.declared && (p.series !== null || p.any_series) && p.trunks_configured;
  return (
    <Notice tone={ready ? "blue" : "amber"}>
      Optional: a campaign that attaches none of your caller IDs calls from ReachLoop&apos;s number{" "}
      <span className="font-mono">{p.number_e164}</span>
      {p.series
        ? ` (${p.series}-series)`
        : p.any_series
          ? ""
          : " (neither 140- nor 1600-series, so calls from it are blocked)"}
      {!p.declared && ", which is not declared yet"}
      {!p.trunks_configured && ", which has no outbound line yet"}. Register your own number to call from it instead.
    </Notice>
  );
}

function CallerIds() {
  const callerIds = useCallerIds();
  const [open, setOpen] = useState(false);
  return (
    <Card>
      <CardHeader
        title="Caller IDs"
        description="Your own numbers for the agent to call from. Each must be declared with the operator; 140-series for promotional calls, 1600-series for service calls."
        actions={
          <Button size="sm" icon={<Plus className="size-3.5" />} onClick={() => setOpen(true)}>
            Register
          </Button>
        }
      />
      <CardBody className="pb-0">
        <PlatformCallerNotice />
      </CardBody>
      {callerIds.isLoading ? (
        <Spinner />
      ) : callerIds.error ? (
        <CardBody>
          <ErrorBox error={callerIds.error} />
        </CardBody>
      ) : callerIds.data?.length ? (
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                <th>Number</th>
                <th>Series</th>
                <th>Declaration</th>
                <th>Trunk</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {callerIds.data.map((c) => (
                <tr key={c.id}>
                  <td className="font-mono">{c.number_e164}</td>
                  <td>
                    <Badge>{c.series}</Badge>
                  </td>
                  <td>
                    {c.declaration_ref ? (
                      <>
                        <span className="font-mono text-xs">{c.declaration_ref}</span>
                        <div className="text-xs text-muted">{formatDate(c.declared_at)}</div>
                      </>
                    ) : (
                      <Badge tone="amber">Not declared</Badge>
                    )}
                  </td>
                  <td className="text-ink-2">{c.trunk_ref ?? "None"}</td>
                  <td>
                    <StatusBadge status={c.status} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState title="No caller IDs of your own">
          Register the numbers your SIP trunk provider allotted, or let campaigns call from ReachLoop&apos;s number.
        </EmptyState>
      )}
      <RegisterCallerId key={String(open)} open={open} onClose={() => setOpen(false)} />
    </Card>
  );
}

// --- WhatsApp -------------------------------------------------------------------------------

const NO_ACCOUNT: WhatsAppAccountIn = { phone_number_id: "", waba_id: "", display_number: "", access_token: "" };

function ConnectWhatsappNumber({ onDone, onCancel }: { onDone: () => void; onCancel: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState(NO_ACCOUNT);
  const connect = useMutation({
    mutationFn: () =>
      api.connectWhatsappAccount({
        ...form,
        display_number: form.display_number.trim(),
        access_token: form.access_token.trim(),
      }),
    onSuccess: (number) => {
      queryClient.setQueryData(keys.whatsappNumber, number);
      queryClient.invalidateQueries({ queryKey: keys.whatsappTemplates });
      setForm(NO_ACCOUNT);
      toast("Your WhatsApp number is connected. Follow-ups now go out from it.");
      onDone();
    },
  });
  const set = (key: keyof WhatsAppAccountIn) => (e: { target: { value: string } }) =>
    setForm({ ...form, [key]: e.target.value });
  return (
    <form
      className="grid gap-4 sm:grid-cols-2"
      onSubmit={(e) => {
        e.preventDefault();
        connect.mutate();
      }}
    >
      <Field label="Display number" htmlFor="wa-display">
        <Input
          id="wa-display"
          value={form.display_number}
          minLength={8}
          maxLength={20}
          onChange={set("display_number")}
          placeholder="+91 98xxx xxxxx"
          required
        />
      </Field>
      <Field label="Phone number ID" htmlFor="wa-phone-id" hint="From the WhatsApp Manager.">
        <Input
          id="wa-phone-id"
          value={form.phone_number_id}
          inputMode="numeric"
          pattern="\d{5,40}"
          onChange={set("phone_number_id")}
          required
        />
      </Field>
      <Field label="WhatsApp Business account ID" htmlFor="wa-waba">
        <Input
          id="wa-waba"
          value={form.waba_id}
          inputMode="numeric"
          pattern="\d{5,40}"
          onChange={set("waba_id")}
          required
        />
      </Field>
      <Field
        label="Access token"
        htmlFor="wa-token"
        hint="A system-user token. It is stored encrypted and never shown again."
      >
        <Input
          id="wa-token"
          type="password"
          autoComplete="off"
          value={form.access_token}
          minLength={20}
          maxLength={1000}
          onChange={set("access_token")}
          required
        />
      </Field>
      <p className="text-xs text-muted sm:col-span-2">
        For replies and STOP to reach you, subscribe this number&apos;s WhatsApp Business account to ReachLoop&apos;s
        webhook. Message templates then come from this account: sync them below.
      </p>
      {connect.error ? <ErrorBox error={connect.error} className="sm:col-span-2" /> : null}
      <div className="flex justify-end gap-2 sm:col-span-2">
        <Button onClick={onCancel} disabled={connect.isPending}>
          Cancel
        </Button>
        <Button type="submit" variant="primary" loading={connect.isPending}>
          Connect
        </Button>
      </div>
    </form>
  );
}

// Follow-ups go out from ReachLoop's WhatsApp number unless the workspace connects its own.
function WhatsAppNumberCard() {
  const number = useWhatsappNumber();
  const queryClient = useQueryClient();
  const toast = useToast();
  const [connecting, setConnecting] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const disconnect = useMutation({
    mutationFn: api.disconnectWhatsappAccount,
    onSuccess: (updated) => {
      queryClient.setQueryData(keys.whatsappNumber, updated);
      queryClient.invalidateQueries({ queryKey: keys.whatsappTemplates });
      setConfirming(false);
      toast("Follow-ups now go out from ReachLoop's WhatsApp number.");
    },
    onError: () => setConfirming(false),
  });
  if (number.isLoading) return <Spinner />;
  if (number.error) return <ErrorBox error={number.error} />;
  const n = number.data!;
  const own = n.source === "own" ? n.own_account : null;
  const platformName = n.platform_display_number ?? "ReachLoop's WhatsApp number";
  return (
    <Card>
      <CardHeader
        title="WhatsApp number"
        description="Confirmations and reminders go out from ReachLoop's WhatsApp number, with your institution's name in each message. You can connect a WhatsApp Business number of your own instead, and go back at any time."
        actions={
          !connecting && (
            <>
              <Button size="sm" onClick={() => setConnecting(true)}>
                {own ? "Replace your number" : "Use your own number"}
              </Button>
              {own && (
                <Button size="sm" onClick={() => setConfirming(true)}>
                  Use ReachLoop&apos;s number
                </Button>
              )}
            </>
          )
        }
      />
      <CardBody className="space-y-4">
        {connecting ? (
          <ConnectWhatsappNumber onDone={() => setConnecting(false)} onCancel={() => setConnecting(false)} />
        ) : (
          <dl className="grid grid-cols-2 gap-4 text-sm sm:grid-cols-4">
            <div>
              <dt className="text-xs text-muted">Sending from</dt>
              <dd className="font-medium">{own ? own.display_number : platformName}</dd>
            </div>
            <div>
              <dt className="text-xs text-muted">Whose number</dt>
              <dd>
                <Badge tone={own ? "green" : "gray"}>{own ? "Your own" : "ReachLoop's"}</Badge>
              </dd>
            </div>
            <div>
              <dt className="text-xs text-muted">Sending</dt>
              <dd>
                <Badge tone={n.sending ? "green" : "amber"}>{n.sending ? "Live" : "Not live yet"}</Badge>
              </dd>
            </div>
            <div>
              <dt className="text-xs text-muted">Replies</dt>
              <dd>
                <Badge tone={n.receiving_replies ? "green" : "amber"}>
                  {n.receiving_replies ? "Received" : "Not set up yet"}
                </Badge>
              </dd>
            </div>
            {own && (
              <>
                <div>
                  <dt className="text-xs text-muted">Phone number ID</dt>
                  <dd className="font-mono text-xs">{own.phone_number_id}</dd>
                </div>
                <div>
                  <dt className="text-xs text-muted">Business account ID</dt>
                  <dd className="font-mono text-xs">{own.waba_id}</dd>
                </div>
              </>
            )}
          </dl>
        )}
        {!n.sending && (
          <Notice tone="amber">
            WhatsApp messages are recorded but not sent yet. ReachLoop turns sending on for every workspace at once.
          </Notice>
        )}
        {disconnect.error ? <ErrorBox error={disconnect.error} /> : null}
      </CardBody>
      <ConfirmDialog
        open={confirming}
        title="Go back to ReachLoop's WhatsApp number?"
        confirmLabel="Use ReachLoop's number"
        loading={disconnect.isPending}
        onConfirm={() => disconnect.mutate()}
        onCancel={() => setConfirming(false)}
      >
        Follow-ups will go out from {platformName}. Your number&apos;s token is erased; replies and STOP sent to your
        number still reach you. You can connect it again later.
      </ConfirmDialog>
    </Card>
  );
}

const TEMPLATE_STATUSES: TemplateStatus[] = ["pending", "approved", "rejected", "paused"];

function TemplateStatusSelect({ template }: { template: WhatsAppTemplateRecord }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const update = useMutation({
    mutationFn: (status: TemplateStatus) =>
      api.putWhatsappTemplate(template.name, template.language, {
        category: template.category,
        status,
        provider_template_id: template.provider_template_id,
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: keys.whatsappTemplates });
      toast("Template status saved.");
    },
    onError: (error) => toast(error.message, "error"),
  });
  return (
    <Select
      aria-label={`Status of ${template.name}`}
      className="w-32 py-1"
      value={template.status}
      disabled={update.isPending}
      onChange={(e) => update.mutate(e.target.value as TemplateStatus)}
    >
      {TEMPLATE_STATUSES.map((s) => (
        <option key={s} value={s}>
          {humanize(s)}
        </option>
      ))}
    </Select>
  );
}

function AddTemplate({ open, onClose }: { open: boolean; onClose: () => void }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [name, setName] = useState("");
  const [language, setLanguage] = useState("en-IN");
  const [category, setCategory] = useState<"utility" | "marketing">("utility");
  const [status, setStatus] = useState<TemplateStatus>("pending");
  const [providerId, setProviderId] = useState("");
  const save = useMutation({
    mutationFn: () =>
      api.putWhatsappTemplate(name.trim(), language, {
        category,
        status,
        provider_template_id: providerId.trim() || null,
      }),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: keys.whatsappTemplates });
      toast("Template recorded.");
      onClose();
    },
  });
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Record a WhatsApp template"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button type="submit" form="wa-template" variant="primary" loading={save.isPending}>
            Save
          </Button>
        </>
      }
    >
      <form
        id="wa-template"
        className="grid gap-4 sm:grid-cols-2"
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate();
        }}
      >
        <Field
          label="Template name"
          htmlFor="tpl-name"
          hint="Exactly as in the campaign playbook, e.g. visit_confirmation."
        >
          <Input
            id="tpl-name"
            value={name}
            pattern="[a-z][a-z0-9_]{0,39}"
            onChange={(e) => setName(e.target.value)}
            required
          />
        </Field>
        <Field label="Language" htmlFor="tpl-language">
          <Select id="tpl-language" value={language} onChange={(e) => setLanguage(e.target.value)}>
            {LANGUAGE_CODES.map((code) => (
              <option key={code} value={code}>
                {languageName(code)}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Category" htmlFor="tpl-category" hint="Utility ₹0.115 a message, marketing ₹0.8631.">
          <Select
            id="tpl-category"
            value={category}
            onChange={(e) => setCategory(e.target.value as "utility" | "marketing")}
          >
            <option value="utility">Utility</option>
            <option value="marketing">Marketing</option>
          </Select>
        </Field>
        <Field label="Status at WhatsApp" htmlFor="tpl-status">
          <Select id="tpl-status" value={status} onChange={(e) => setStatus(e.target.value as TemplateStatus)}>
            {TEMPLATE_STATUSES.map((s) => (
              <option key={s} value={s}>
                {humanize(s)}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Provider template ID" htmlFor="tpl-provider" className="sm:col-span-2">
          <Input id="tpl-provider" value={providerId} maxLength={100} onChange={(e) => setProviderId(e.target.value)} />
        </Field>
        {save.error ? <ErrorBox error={save.error} className="sm:col-span-2" /> : null}
      </form>
    </Dialog>
  );
}

function WhatsAppTemplates() {
  const templates = useWhatsappTemplates();
  const queryClient = useQueryClient();
  const toast = useToast();
  const [adding, setAdding] = useState(false);
  const sync = useMutation({
    mutationFn: api.syncWhatsappTemplates,
    onSuccess: (counts) => {
      queryClient.invalidateQueries({ queryKey: keys.whatsappTemplates });
      toast(`Synced: ${counts.added} added, ${counts.updated} updated, ${counts.skipped} skipped.`);
    },
  });
  return (
    <Card>
      <CardHeader
        title="Message templates"
        description="WhatsApp must approve each template before the playbook can send it."
        actions={
          <>
            <Button
              size="sm"
              icon={<RefreshCw className="size-3.5" />}
              loading={sync.isPending}
              onClick={() => sync.mutate()}
            >
              Sync from WhatsApp
            </Button>
            <Button size="sm" icon={<Plus className="size-3.5" />} onClick={() => setAdding(true)}>
              Record by hand
            </Button>
          </>
        }
      />
      {sync.error ? (
        <CardBody>
          <ErrorBox error={sync.error} title="Sync failed" />
        </CardBody>
      ) : null}
      {templates.isLoading ? (
        <Spinner />
      ) : templates.error ? (
        <CardBody>
          <ErrorBox error={templates.error} />
        </CardBody>
      ) : templates.data?.length ? (
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Language</th>
                <th>Category</th>
                <th>Status</th>
                <th>Updated</th>
              </tr>
            </thead>
            <tbody>
              {templates.data.map((t) => (
                <tr key={t.id}>
                  <td className="font-mono text-xs">{t.name}</td>
                  <td>{languageName(t.language)}</td>
                  <td>{humanize(t.category)}</td>
                  <td>
                    <TemplateStatusSelect template={t} />
                  </td>
                  <td className="text-muted">{formatDateTime(t.updated_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState title="No templates recorded">
          Sync them from WhatsApp, or record each template the campaign playbook names and set its status by hand.
        </EmptyState>
      )}
      <AddTemplate key={String(adding)} open={adding} onClose={() => setAdding(false)} />
    </Card>
  );
}

// --- Opt-outs -------------------------------------------------------------------------------

function OptOuts() {
  const toast = useToast();
  const [form, setForm] = useState<OptOutIn>({ phone: "", source: "call", reason: "" });
  const [confirming, setConfirming] = useState(false);
  const record = useMutation({
    mutationFn: () =>
      api.optOut({ phone: form.phone.trim(), source: form.source, reason: form.reason?.trim() || null }),
    onSuccess: (result) => {
      toast(result.created ? "Number blocked on every channel." : "This number was already opted out.");
      setConfirming(false);
      setForm({ phone: "", source: "call", reason: "" });
    },
    onError: () => setConfirming(false),
  });
  return (
    <Card>
      <CardHeader
        title="Record an opt-out"
        description="The agent and WhatsApp STOP record opt-outs on their own. Record here a request that reached you another way, such as by email or at the front desk."
      />
      <CardBody>
        <form
          className="grid gap-4 sm:grid-cols-3"
          onSubmit={(e) => {
            e.preventDefault();
            record.reset();
            setConfirming(true);
          }}
        >
          <Field label="Phone number" htmlFor="opt-phone">
            <Input
              id="opt-phone"
              value={form.phone}
              maxLength={30}
              onChange={(e) => setForm({ ...form, phone: e.target.value })}
              placeholder="+91 98xxx xxxxx"
              required
            />
          </Field>
          <Field label="How they asked" htmlFor="opt-source">
            <Select
              id="opt-source"
              value={form.source}
              onChange={(e) => setForm({ ...form, source: e.target.value as OptOutIn["source"] })}
            >
              <option value="call">Phone call</option>
              <option value="whatsapp">WhatsApp</option>
              <option value="sms">SMS</option>
              <option value="email">Email</option>
              <option value="api">Other</option>
            </Select>
          </Field>
          <Field label="Reason (optional)" htmlFor="opt-reason">
            <Input
              id="opt-reason"
              value={form.reason ?? ""}
              maxLength={200}
              onChange={(e) => setForm({ ...form, reason: e.target.value })}
            />
          </Field>
          {record.error ? <ErrorBox error={record.error} className="sm:col-span-3" /> : null}
          <div className="sm:col-span-3">
            <Button type="submit" variant="danger" icon={<ShieldOff className="size-4" />}>
              Block this number
            </Button>
          </div>
        </form>
      </CardBody>
      <ConfirmDialog
        open={confirming}
        title="Block this number everywhere?"
        confirmLabel="Block number"
        danger
        loading={record.isPending}
        onConfirm={() => record.mutate()}
        onCancel={() => setConfirming(false)}
      >
        <p>
          <span className="font-mono">{form.phone}</span> will never be called or messaged again by any campaign in this
          workspace. An opt-out is permanent: it cannot be removed.
        </p>
      </ConfirmDialog>
    </Card>
  );
}

// --- Credits --------------------------------------------------------------------------------

function Credits() {
  const credits = useCredits();
  if (credits.isLoading) return <Spinner />;
  if (credits.error) return <ErrorBox error={credits.error} />;
  const c = credits.data!;
  const balance = Number(c.balance_inr);
  return (
    <div className="space-y-6">
      <StatRow className="lg:max-w-2xl">
        <Stat label="Balance" value={formatInr(c.balance_inr)} tone={balance <= 0 ? "bad" : "default"} />
        <Stat
          label="Voice rate"
          value={formatInr(c.voice_rate_inr_per_minute)}
          hint={
            balance > 0 && Number(c.voice_rate_inr_per_minute) > 0
              ? `About ${Math.floor(balance / Number(c.voice_rate_inr_per_minute)).toLocaleString("en-IN")} minutes left`
              : "per connected minute"
          }
        />
      </StatRow>
      <Notice tone="blue">
        Calling pauses itself when the balance runs low. To add credit after a payment, an admin runs the top-up
        command.
      </Notice>
      <Card>
        <CardHeader
          title="Recent entries"
          description={
            c.recent.length >= LIST_LIMITS.creditEntries ? `The latest ${LIST_LIMITS.creditEntries}.` : undefined
          }
        />
        {c.recent.length ? (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>When</th>
                  <th>What</th>
                  <th>Reference</th>
                  <th className="text-right">Amount</th>
                </tr>
              </thead>
              <tbody>
                {c.recent.map((e, i) => {
                  const delta = Number(e.delta_inr);
                  return (
                    <tr key={i}>
                      <td className="text-ink-2">{formatDateTime(e.created_at)}</td>
                      <td>{humanize(e.reason)}</td>
                      <td className="font-mono text-xs text-muted">{e.ref ?? "None"}</td>
                      <td className={`text-right font-medium tabular-nums ${delta > 0 ? "text-success" : "text-ink"}`}>
                        {delta > 0 ? "+" : ""}
                        {formatInr(e.delta_inr)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState title="No entries yet" />
        )}
      </Card>
    </div>
  );
}

export function Settings() {
  const [params, setParams] = useSearchParams();
  const tab = (TABS.some((t) => t.key === params.get("tab")) ? params.get("tab") : "compliance") as Tab;
  return (
    <>
      <PageHeader title="Settings" description="Most settings need the admin or owner role." />
      <Tabs
        label="Settings sections"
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
        {tab === "compliance" && (
          <div className="space-y-6">
            <A2pDeclaration />
            <CallerIds />
          </div>
        )}
        {tab === "whatsapp" && (
          <div className="space-y-6">
            <WhatsAppNumberCard />
            <MessageLibrary />
            <WhatsAppDetails />
            <WhatsAppTemplates />
          </div>
        )}
        {tab === "growth" && (
          <div className="space-y-6">
            <CounsellorsCard />
            <GrowthAssumptions />
          </div>
        )}
        {tab === "leads" && <LeadSources />}
        {tab === "opt-outs" && <OptOuts />}
        {tab === "data-sharing" && <DataSharing />}
        {tab === "credits" && <Credits />}
      </Tabs>
    </>
  );
}
