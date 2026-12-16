// Platform > Workspaces: every school, its status, money and activity; and creating a new one,
// whose owner key is shown once.

import { useMutation } from "@tanstack/react-query";
import { Building2, Plus, Search } from "lucide-react";
import { useMemo, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { PLANS, platformApi, usePlatformWorkspaces, type WorkspaceCreated } from "../../api/platform";
import { ErrorBox } from "../../components/feedback";
import { ShownOnce } from "../../components/secrets";
import {
  Button,
  Card,
  CardBody,
  Checkbox,
  Dialog,
  EmptyState,
  Field,
  Input,
  PageHeader,
  Select,
  Spinner,
  StatusBadge,
} from "../../components/ui";
import { formatCount, formatInr, formatRelative, humanize } from "../../lib/format";
import { useRefreshPlatform } from "./parts";

function CreateWorkspaceDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const refresh = useRefreshPlatform();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [plan, setPlan] = useState<string>("pilot");
  const [regulated, setRegulated] = useState(false);
  const [a2p, setA2p] = useState("");
  const [credit, setCredit] = useState("");
  const [creditRef, setCreditRef] = useState("");
  const [created, setCreated] = useState<WorkspaceCreated | null>(null);

  const create = useMutation({
    mutationFn: () =>
      platformApi.createWorkspace({
        name: name.trim(),
        plan,
        regulated_entity: regulated,
        a2p_declaration_ref: a2p.trim() || null,
        opening_credit_inr: credit.trim() || null,
        opening_credit_ref: creditRef.trim() || null,
      }),
    onSuccess: (result) => {
      setCreated(result);
      void refresh();
    },
  });

  function close() {
    setName("");
    setPlan("pilot");
    setRegulated(false);
    setA2p("");
    setCredit("");
    setCreditRef("");
    setCreated(null);
    create.reset();
    onClose();
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }

  if (created) {
    return (
      <Dialog
        open={open}
        onClose={close}
        title={`${created.workspace.name} is ready`}
        footer={
          <>
            <Button onClick={close}>Done</Button>
            <Button
              variant="primary"
              onClick={() => {
                const id = created.workspace.id;
                close();
                void navigate(`/platform/workspaces/${id}`);
              }}
            >
              Open its page
            </Button>
          </>
        }
      >
        <ShownOnce what="owner key" value={created.owner_key}>
          <p className="text-sm text-ink-2">
            Give it to the school's owner over a secure channel. They sign in to the console with it and can create keys
            for their team. If it is lost, issue a new one from the workspace's Keys tab.
          </p>
        </ShownOnce>
      </Dialog>
    );
  }

  return (
    <Dialog
      open={open}
      onClose={close}
      title="New workspace"
      footer={
        <>
          <Button onClick={close} disabled={create.isPending}>
            Cancel
          </Button>
          <Button variant="primary" type="submit" form="new-workspace" loading={create.isPending}>
            Create workspace
          </Button>
        </>
      }
    >
      <form id="new-workspace" onSubmit={submit} className="space-y-4">
        <Field label="School or organisation name" htmlFor="ws-name">
          <Input
            id="ws-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            required
            minLength={2}
            maxLength={200}
          />
        </Field>
        <Field label="Plan" htmlFor="ws-plan">
          <Select id="ws-plan" value={plan} onChange={(e) => setPlan(e.target.value)}>
            {PLANS.map((p) => (
              <option key={p} value={p}>
                {humanize(p)}
              </option>
            ))}
          </Select>
        </Field>
        <Field
          label="A2P declaration reference"
          htmlFor="ws-a2p"
          hint="Optional. Needed before it calls from its own number."
        >
          <Input id="ws-a2p" value={a2p} onChange={(e) => setA2p(e.target.value)} maxLength={200} />
        </Field>
        <Checkbox
          checked={regulated}
          onChange={(e) => setRegulated(e.target.checked)}
          label="Regulated entity"
          hint="RBI, SEBI, IRDAI or PFRDA regulated: stricter calling rules apply."
        />
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Opening credit (₹)" htmlFor="ws-credit" hint="Optional, after payment.">
            <Input
              id="ws-credit"
              inputMode="decimal"
              value={credit}
              onChange={(e) => setCredit(e.target.value)}
              pattern="^\d+(\.\d{1,2})?$"
            />
          </Field>
          <Field label="Invoice or payment ref" htmlFor="ws-credit-ref">
            <Input
              id="ws-credit-ref"
              value={creditRef}
              onChange={(e) => setCreditRef(e.target.value)}
              required={Boolean(credit.trim())}
              maxLength={100}
            />
          </Field>
        </div>
        {create.error ? <ErrorBox error={create.error} /> : null}
      </form>
    </Dialog>
  );
}

export function PlatformWorkspaces() {
  const workspaces = usePlatformWorkspaces();
  const [creating, setCreating] = useState(false);
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("");

  const shown = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return (workspaces.data ?? []).filter(
      (w) => (!needle || w.name.toLowerCase().includes(needle)) && (!status || w.status === status),
    );
  }, [workspaces.data, q, status]);

  return (
    <>
      <PageHeader
        title="Workspaces"
        description="Every school on ReachLoop. Charged, cost and calls cover the last 30 days."
        actions={
          <Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>
            New workspace
          </Button>
        }
      />
      <Card>
        <div className="flex flex-wrap items-end gap-3 border-b border-rule px-5 py-3.5">
          <Field label="Search" htmlFor="ws-search" className="min-w-56 flex-1">
            <div className="relative">
              <Search
                className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted"
                aria-hidden
              />
              <Input
                id="ws-search"
                value={q}
                onChange={(e) => setQ(e.target.value)}
                className="pl-9"
                placeholder="Name"
              />
            </div>
          </Field>
          <Field label="Status" htmlFor="ws-status">
            <Select id="ws-status" value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">All</option>
              <option value="active">Active</option>
              <option value="suspended">Suspended</option>
            </Select>
          </Field>
        </div>
        {workspaces.isLoading ? (
          <Spinner label="Loading workspaces" />
        ) : workspaces.error ? (
          <CardBody>
            <ErrorBox error={workspaces.error} />
          </CardBody>
        ) : shown.length ? (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>Workspace</th>
                  <th>Status</th>
                  <th>Plan</th>
                  <th className="text-right">Balance</th>
                  <th className="text-right">Charged</th>
                  <th className="text-right">Cost</th>
                  <th className="text-right">Calls</th>
                  <th className="text-right">Contacts</th>
                  <th>Last call</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((w) => (
                  <tr key={w.id}>
                    <td>
                      <Link
                        to={`/platform/workspaces/${w.id}`}
                        className="font-medium text-accent-strong hover:underline"
                      >
                        {w.name}
                      </Link>
                      {w.running_campaigns > 0 && (
                        <div className="text-xs text-muted">{w.running_campaigns} campaign(s) running</div>
                      )}
                    </td>
                    <td>
                      <StatusBadge status={w.status} />
                    </td>
                    <td className="capitalize">{w.plan}</td>
                    <td className="text-right tabular-nums">{formatInr(w.balance_inr)}</td>
                    <td className="text-right tabular-nums">{formatInr(w.spend_30d_inr)}</td>
                    <td className="text-right tabular-nums">{formatInr(w.cost_30d_inr)}</td>
                    <td className="text-right tabular-nums">{formatCount(w.calls_30d)}</td>
                    <td className="text-right tabular-nums">{formatCount(w.contacts)}</td>
                    <td className="text-muted">{w.last_call_at ? formatRelative(w.last_call_at) : "Never"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState icon={<Building2 />} title={q || status ? "No workspace matches" : "No workspaces yet"}>
            {q || status ? "Clear a filter to see more." : "Create the first one for a school."}
          </EmptyState>
        )}
      </Card>
      <CreateWorkspaceDialog open={creating} onClose={() => setCreating(false)} />
    </>
  );
}
