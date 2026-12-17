// Platform > one workspace: its figures, settings, money, keys and its own log; suspending it; and
// opening it as its owner for a limited, logged time.

import { useMutation } from "@tanstack/react-query";
import { KeyRound, Plus, ShieldAlert } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link, useParams, useSearchParams } from "react-router";
import {
  PLANS,
  platformApi,
  usePlatformWorkspace,
  type PlatformKey,
  type PlatformKeyCreated,
  type PlatformWorkspaceDetail,
} from "../../api/platform";
import { ErrorBox, useToast } from "../../components/feedback";
import { ShownOnce } from "../../components/secrets";
import { useUnsavedChanges } from "../../components/unsaved";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Checkbox,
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
  Textarea,
} from "../../components/ui";
import { formatCount, formatDateTime, formatInr, formatRelative, humanize, shortId } from "../../lib/format";
import { ROLE_NAMES } from "../../lib/labels";
import { MIN_REASON, OpenWorkspaceDialog, actionLabel, platformActor, useRefreshPlatform } from "./parts";

type Tab = "settings" | "money" | "keys" | "log";
const TABS: { key: Tab; label: string }[] = [
  { key: "settings", label: "Settings" },
  { key: "money", label: "Money" },
  { key: "keys", label: "Keys" },
  { key: "log", label: "Log" },
];

// --- Settings -----------------------------------------------------------------------------------

function SettingsTab({ workspace }: { workspace: PlatformWorkspaceDetail }) {
  const refresh = useRefreshPlatform();
  const toast = useToast();
  const initial = {
    name: workspace.name,
    plan: workspace.plan,
    rate: workspace.voice_rate_inr_per_minute,
    regulated: workspace.regulated_entity,
    a2p: workspace.a2p_declaration_ref ?? "",
  };
  const [form, setForm] = useState(initial);
  const dirty = JSON.stringify(form) !== JSON.stringify(initial);
  useUnsavedChanges(dirty);

  const save = useMutation({
    mutationFn: () =>
      platformApi.updateWorkspace(workspace.id, {
        name: form.name.trim(),
        plan: form.plan,
        voice_rate_inr_per_minute: form.rate.trim(),
        regulated_entity: form.regulated,
        a2p_declaration_ref: form.a2p.trim() || null,
      }),
    onSuccess: () => {
      void refresh();
      toast("Workspace saved.");
    },
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    save.mutate();
  }

  return (
    <Card>
      <CardHeader
        title="Settings"
        description="Changes are recorded in the platform log and the workspace's own log."
      />
      <CardBody>
        <form onSubmit={submit} className="grid max-w-2xl gap-4 sm:grid-cols-2">
          <Field label="Name" htmlFor="set-name" className="sm:col-span-2">
            <Input
              id="set-name"
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              required
              minLength={2}
              maxLength={200}
            />
          </Field>
          <Field label="Plan" htmlFor="set-plan">
            <Select id="set-plan" value={form.plan} onChange={(e) => setForm({ ...form, plan: e.target.value })}>
              {PLANS.map((p) => (
                <option key={p} value={p}>
                  {humanize(p)}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Voice rate (₹ per connected minute)" htmlFor="set-rate" hint="What its calls are charged.">
            <Input
              id="set-rate"
              inputMode="decimal"
              value={form.rate}
              onChange={(e) => setForm({ ...form, rate: e.target.value })}
              pattern="^\d+(\.\d{1,4})?$"
              required
            />
          </Field>
          <Field label="A2P declaration reference" htmlFor="set-a2p" className="sm:col-span-2">
            <Input
              id="set-a2p"
              value={form.a2p}
              onChange={(e) => setForm({ ...form, a2p: e.target.value })}
              maxLength={200}
            />
          </Field>
          <Checkbox
            className="sm:col-span-2"
            checked={form.regulated}
            onChange={(e) => setForm({ ...form, regulated: e.target.checked })}
            label="Regulated entity"
            hint="RBI, SEBI, IRDAI or PFRDA regulated."
          />
          {save.error ? <ErrorBox error={save.error} className="sm:col-span-2" /> : null}
          <div className="flex gap-2 sm:col-span-2">
            <Button type="submit" variant="primary" loading={save.isPending} disabled={!dirty}>
              Save changes
            </Button>
            {dirty && <Button onClick={() => setForm(initial)}>Undo</Button>}
          </div>
        </form>
      </CardBody>
      <CardBody className="border-t border-rule">
        <dl className="grid gap-x-8 gap-y-2 text-sm sm:grid-cols-[auto_auto_auto] sm:justify-start">
          <div>
            <dt className="text-xs text-muted">Workspace id</dt>
            <dd className="font-mono text-xs text-ink-2">{workspace.id}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted">Created</dt>
            <dd className="text-ink-2">{formatDateTime(workspace.created_at)}</dd>
          </div>
          <div>
            <dt className="text-xs text-muted">Time zone</dt>
            <dd className="text-ink-2">{workspace.timezone}</dd>
          </div>
        </dl>
      </CardBody>
    </Card>
  );
}

// --- Money --------------------------------------------------------------------------------------

function MoneyTab({ workspace }: { workspace: PlatformWorkspaceDetail }) {
  const refresh = useRefreshPlatform();
  const toast = useToast();
  const [kind, setKind] = useState<"add" | "correct">("add");
  const [amount, setAmount] = useState("");
  const [ref, setRef] = useState("");
  const [note, setNote] = useState("");

  const adjust = useMutation({
    mutationFn: () =>
      platformApi.adjustCredit(workspace.id, {
        amount_inr: kind === "add" ? amount.trim() : `-${amount.trim()}`,
        ref: ref.trim(),
        note: note.trim() || null,
      }),
    onSuccess: (result) => {
      void refresh();
      toast(`Balance is now ${formatInr(result.balance_inr)}.`);
      setAmount("");
      setRef("");
      setNote("");
    },
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    adjust.mutate();
  }

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,22rem)_minmax(0,1fr)]">
      <Card>
        <CardHeader title="Add or correct credit" />
        <CardBody>
          <form onSubmit={submit} className="space-y-4">
            <Field label="What" htmlFor="credit-kind">
              <Select id="credit-kind" value={kind} onChange={(e) => setKind(e.target.value as "add" | "correct")}>
                <option value="add">Add credit after a payment</option>
                <option value="correct">Take credit away (a correction)</option>
              </Select>
            </Field>
            <Field label="Amount (₹)" htmlFor="credit-amount">
              <Input
                id="credit-amount"
                inputMode="decimal"
                value={amount}
                onChange={(e) => setAmount(e.target.value)}
                pattern="^\d+(\.\d{1,2})?$"
                required
              />
            </Field>
            <Field
              label={kind === "add" ? "Invoice or payment reference" : "Ticket or reference"}
              htmlFor="credit-ref"
              hint="Each reference is used once per workspace, so a double submit credits once."
            >
              <Input id="credit-ref" value={ref} onChange={(e) => setRef(e.target.value)} required maxLength={100} />
            </Field>
            <Field label={kind === "add" ? "Note (optional)" : "Why"} htmlFor="credit-note">
              <Textarea
                id="credit-note"
                value={note}
                onChange={(e) => setNote(e.target.value)}
                required={kind === "correct"}
                maxLength={500}
              />
            </Field>
            {adjust.error ? <ErrorBox error={adjust.error} /> : null}
            <Button type="submit" variant={kind === "add" ? "primary" : "danger"} loading={adjust.isPending}>
              {kind === "add" ? "Add credit" : "Take credit away"}
            </Button>
          </form>
        </CardBody>
      </Card>
      <Card>
        <CardHeader
          title="Credit ledger"
          description={`Latest ${workspace.credit_entries.length} entries, newest first.`}
        />
        {workspace.credit_entries.length ? (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>When</th>
                  <th>What</th>
                  <th>Reference</th>
                  <th className="text-right">Change</th>
                </tr>
              </thead>
              <tbody>
                {workspace.credit_entries.map((entry) => {
                  const delta = Number(entry.delta_inr);
                  return (
                    <tr key={entry.id}>
                      <td className="whitespace-nowrap text-muted">{formatDateTime(entry.created_at)}</td>
                      <td>{humanize(entry.reason)}</td>
                      <td className="font-mono text-xs">{entry.ref ?? "None"}</td>
                      <td className={`text-right tabular-nums ${delta < 0 ? "text-ink-2" : "text-success"}`}>
                        {delta > 0 ? "+" : ""}
                        {formatInr(entry.delta_inr)}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState title="No credit entries yet" />
        )}
      </Card>
    </div>
  );
}

// --- Keys ---------------------------------------------------------------------------------------

function IssueKeyDialog({ workspaceId, open, onClose }: { workspaceId: string; open: boolean; onClose: () => void }) {
  const refresh = useRefreshPlatform();
  const [name, setName] = useState("");
  const [role, setRole] = useState("owner");
  const [created, setCreated] = useState<PlatformKeyCreated | null>(null);
  const issue = useMutation({
    mutationFn: () => platformApi.issueKey(workspaceId, { name: name.trim(), role }),
    onSuccess: (key) => {
      setCreated(key);
      void refresh();
    },
  });

  function close() {
    setName("");
    setRole("owner");
    setCreated(null);
    issue.reset();
    onClose();
  }

  return (
    <Dialog
      open={open}
      onClose={close}
      title={created ? "Key issued" : "Issue a console key"}
      footer={
        created ? (
          <Button onClick={close}>Done</Button>
        ) : (
          <>
            <Button onClick={close} disabled={issue.isPending}>
              Cancel
            </Button>
            <Button variant="primary" type="submit" form="issue-key" loading={issue.isPending}>
              Issue key
            </Button>
          </>
        )
      }
    >
      {created ? (
        <ShownOnce what="API key" value={created.key}>
          <p className="text-sm text-ink-2">Hand it to the person over a secure channel.</p>
        </ShownOnce>
      ) : (
        <form
          id="issue-key"
          className="space-y-4"
          onSubmit={(event) => {
            event.preventDefault();
            issue.mutate();
          }}
        >
          <Field label="Name" htmlFor="key-name" hint="Whose key or what it is for, e.g. “Principal” or “Front desk”.">
            <Input id="key-name" value={name} onChange={(e) => setName(e.target.value)} required maxLength={100} />
          </Field>
          <Field label="Role" htmlFor="key-role">
            <Select id="key-role" value={role} onChange={(e) => setRole(e.target.value)}>
              {Object.entries(ROLE_NAMES).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </Select>
          </Field>
          {issue.error ? <ErrorBox error={issue.error} /> : null}
        </form>
      )}
    </Dialog>
  );
}

function KeysTab({ workspace }: { workspace: PlatformWorkspaceDetail }) {
  const refresh = useRefreshPlatform();
  const toast = useToast();
  const [issuing, setIssuing] = useState(false);
  const [revoking, setRevoking] = useState<PlatformKey | null>(null);
  const [reason, setReason] = useState("");
  const revoke = useMutation({
    mutationFn: (key: PlatformKey) => platformApi.revokeKey(workspace.id, key.id, reason.trim() || undefined),
    onSuccess: (key) => {
      void refresh();
      toast(`${key.name} revoked.`);
      setRevoking(null);
      setReason("");
    },
  });

  return (
    <Card>
      <CardHeader
        title="Keys"
        description="Console keys sign people in; data keys let the school's own systems read its data. Revoking works at once."
        actions={
          <Button icon={<Plus />} onClick={() => setIssuing(true)}>
            Issue console key
          </Button>
        }
      />
      {workspace.keys.length ? (
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Kind</th>
                <th>Key</th>
                <th>Status</th>
                <th>Last used</th>
                <th>Created</th>
                <th>
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {workspace.keys.map((key) => (
                <tr key={key.id}>
                  <td>
                    <div className="font-medium text-ink">{key.name}</div>
                    {key.purpose && <div className="max-w-[40ch] truncate text-xs text-muted">{key.purpose}</div>}
                  </td>
                  <td>
                    {key.support ? (
                      <Badge tone="violet">Support</Badge>
                    ) : key.kind === "data" ? (
                      <Badge tone="blue">Data</Badge>
                    ) : (
                      (ROLE_NAMES[key.role] ?? humanize(key.role))
                    )}
                  </td>
                  <td className="font-mono text-xs">{key.prefix}…</td>
                  <td>
                    <StatusBadge
                      status={key.status === "active" ? "active" : key.status === "expired" ? "closed" : "cancelled"}
                      label={key.status}
                    />
                  </td>
                  <td className="text-muted">{key.last_used_at ? formatRelative(key.last_used_at) : "Never"}</td>
                  <td className="whitespace-nowrap text-muted">
                    {formatDateTime(key.created_at)}
                    {key.created_by && <div className="text-xs">{platformActor(key.created_by)}</div>}
                  </td>
                  <td className="text-right">
                    {key.status === "active" && (
                      <Button size="sm" variant="ghost" onClick={() => setRevoking(key)}>
                        Revoke
                      </Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState icon={<KeyRound />} title="No keys" />
      )}
      <IssueKeyDialog workspaceId={workspace.id} open={issuing} onClose={() => setIssuing(false)} />
      <ConfirmDialog
        open={revoking !== null}
        danger
        title={`Revoke ${revoking?.name ?? "this key"}?`}
        confirmLabel="Revoke key"
        loading={revoke.isPending}
        onCancel={() => {
          setRevoking(null);
          revoke.reset();
        }}
        onConfirm={() => revoking && revoke.mutate(revoking)}
      >
        <p>Whoever holds it is signed out at once and cannot sign in with it again.</p>
        <Field label="Reason (optional)" htmlFor="revoke-reason" className="mt-4">
          <Input id="revoke-reason" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} />
        </Field>
        {revoke.error ? <ErrorBox error={revoke.error} className="mt-4" /> : null}
      </ConfirmDialog>
    </Card>
  );
}

// --- Log ----------------------------------------------------------------------------------------

function LogTab({ workspace }: { workspace: PlatformWorkspaceDetail }) {
  return (
    <Card>
      <CardHeader
        title="Workspace log"
        description={`The workspace's own record, the latest ${workspace.log.length} entries. Platform actions appear here too.`}
      />
      {workspace.log.length ? (
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                <th>When</th>
                <th>Who</th>
                <th>What</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {workspace.log.map((entry) => (
                <tr key={entry.id}>
                  <td className="whitespace-nowrap text-muted">{formatDateTime(entry.created_at)}</td>
                  <td>
                    {entry.actor_type === "platform" ? (
                      <Badge tone="violet">Platform {shortId(entry.actor_id)}</Badge>
                    ) : (
                      platformActor(`${entry.actor_type}:${entry.actor_id}`)
                    )}
                  </td>
                  <td>{actionLabel(entry.action)}</td>
                  <td className="text-ink-2">{entry.reason ?? ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState title="Nothing recorded yet" />
      )}
    </Card>
  );
}

// --- The page -----------------------------------------------------------------------------------

export function PlatformWorkspace() {
  const { workspaceId = "" } = useParams();
  const workspace = usePlatformWorkspace(workspaceId);
  const refresh = useRefreshPlatform();
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const tab = TABS.find((t) => t.key === params.get("tab"))?.key ?? "settings";
  const [opening, setOpening] = useState(false);
  const [suspending, setSuspending] = useState(false);
  const [reason, setReason] = useState("");

  const suspend = useMutation({
    mutationFn: () => platformApi.suspend(workspaceId, reason.trim()),
    onSuccess: () => {
      void refresh();
      toast("Workspace suspended.");
      setSuspending(false);
      setReason("");
    },
  });
  const reactivate = useMutation({
    mutationFn: () => platformApi.reactivate(workspaceId),
    onSuccess: () => {
      void refresh();
      toast("Workspace reactivated.");
    },
  });

  if (workspace.isLoading) return <Spinner label="Loading the workspace" />;
  if (workspace.error || !workspace.data) return <ErrorBox error={workspace.error} />;
  const w = workspace.data;
  const suspended = w.status === "suspended";

  return (
    <>
      <PageHeader
        eyebrow={<Link to="/platform/workspaces">Workspaces</Link>}
        title={
          <span className="inline-flex flex-wrap items-center gap-3">
            {w.name} <StatusBadge status={w.status} />
          </span>
        }
        documentTitle={w.name}
        description={`${humanize(w.plan)} plan · created ${formatDateTime(w.created_at)}`}
        actions={
          <>
            {suspended ? (
              <Button onClick={() => reactivate.mutate()} loading={reactivate.isPending}>
                Reactivate
              </Button>
            ) : (
              <Button variant="danger" onClick={() => setSuspending(true)}>
                Suspend
              </Button>
            )}
            <Button variant="primary" icon={<ShieldAlert />} onClick={() => setOpening(true)}>
              Open as owner
            </Button>
          </>
        }
      />

      {suspended && (
        <Notice tone="red" title="Suspended" className="mb-6">
          {w.suspended_reason} · since {formatDateTime(w.suspended_at)}. Its keys do not work, nothing is dialled and
          nothing is sent until you reactivate it.
        </Notice>
      )}
      {reactivate.error ? <ErrorBox error={reactivate.error} className="mb-6" /> : null}

      <StatRow className="mb-8">
        <Stat label="Balance" value={formatInr(w.balance_inr)} tone={Number(w.balance_inr) <= 0 ? "bad" : "default"} />
        <Stat label="Charged (30 d)" value={formatInr(w.spend_30d_inr)} />
        <Stat label="Cost to serve (30 d)" value={formatInr(w.cost_30d_inr)} />
        <Stat
          label="Calls (30 d)"
          value={formatCount(w.calls_30d)}
          hint={w.last_call_at ? `Last ${formatRelative(w.last_call_at)}` : "None yet"}
        />
        <Stat label="Contacts" value={formatCount(w.contacts)} />
        <Stat label="Campaigns" value={formatCount(w.campaigns)} hint={`${w.running_campaigns} running`} />
      </StatRow>

      <Tabs
        tabs={TABS}
        value={tab}
        onChange={(key) => setParams({ tab: key }, { replace: true })}
        label="Workspace sections"
      >
        {tab === "settings" && <SettingsTab key={w.id + w.name + w.plan + w.voice_rate_inr_per_minute} workspace={w} />}
        {tab === "money" && <MoneyTab workspace={w} />}
        {tab === "keys" && <KeysTab workspace={w} />}
        {tab === "log" && <LogTab workspace={w} />}
      </Tabs>

      <OpenWorkspaceDialog
        workspaceId={w.id}
        workspaceName={w.name}
        suspended={suspended}
        open={opening}
        onClose={() => setOpening(false)}
      />
      <ConfirmDialog
        open={suspending}
        danger
        title={`Suspend ${w.name}?`}
        confirmLabel="Suspend workspace"
        loading={suspend.isPending}
        onCancel={() => {
          setSuspending(false);
          suspend.reset();
        }}
        onConfirm={() => {
          if (reason.trim().length >= MIN_REASON) suspend.mutate();
        }}
      >
        <p>
          Its people are signed out and their keys stop working, data keys included. No campaign dials and nothing is
          sent on WhatsApp. Its data stays as it is, and you can still open it as its owner.
        </p>
        <Field
          label="Why"
          htmlFor="suspend-reason"
          className="mt-4"
          hint="Recorded in the platform log and in the workspace's own log."
          error={reason && reason.trim().length < MIN_REASON ? `At least ${MIN_REASON} characters.` : undefined}
        >
          <Textarea id="suspend-reason" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={500} />
        </Field>
        {suspend.error ? <ErrorBox error={suspend.error} className="mt-4" /> : null}
      </ConfirmDialog>
    </>
  );
}
