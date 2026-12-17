// Settings > Data sharing: data keys that let the workspace's own systems read its data through the
// data API, and webhooks that tell those systems when something changed. Owners and admins only.
// A data key and a signing secret are each shown once, when made; the server keeps only hashes or
// encrypted copies.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { KeyRound, Plus, Send, Webhook } from "lucide-react";
import { useState, type FormEvent } from "react";
import { api } from "../api/endpoints";
import { keys, useDataAccessCatalogue, useDataKeys, useWebhookDeliveries, useWebhookEndpoints } from "../api/queries";
import type { DataAccessCatalogue, DataKey, WebhookEndpoint } from "../api/types";
import { ErrorBox, useToast } from "../components/feedback";
import { ShownOnce } from "../components/secrets";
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
  Select,
  Spinner,
  StatusBadge,
  Textarea,
} from "../components/ui";
import { actorName, formatDate, formatDateTime, formatRelative } from "../lib/format";

const EXPIRY_CHOICES = [30, 90, 180, 365];

// --- Data keys ----------------------------------------------------------------------------------

function CreateKeyDialog({
  open,
  onClose,
  catalogue,
}: {
  open: boolean;
  onClose: () => void;
  catalogue: DataAccessCatalogue;
}) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [purpose, setPurpose] = useState("");
  const [scopes, setScopes] = useState<string[]>([]);
  const [days, setDays] = useState(90);
  const [cidrs, setCidrs] = useState("");
  const create = useMutation({
    mutationFn: () =>
      api.createDataKey({
        name: name.trim(),
        purpose: purpose.trim(),
        scopes,
        expires_in_days: days,
        allowed_cidrs: cidrs
          .split(/[\s,]+/)
          .map((c) => c.trim())
          .filter(Boolean),
      }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: keys.dataKeys }),
  });

  const close = () => {
    setName("");
    setPurpose("");
    setScopes([]);
    setDays(90);
    setCidrs("");
    create.reset();
    onClose();
  };

  const toggle = (scope: string, on: boolean) => {
    const info = catalogue.scopes.find((s) => s.scope === scope);
    setScopes((current) => {
      let next = on ? [...current, scope] : current.filter((s) => s !== scope);
      // A sensitive scope brings its base scope; dropping a base scope drops what depends on it.
      if (on && info?.needs && !next.includes(info.needs)) next = [...next, info.needs];
      if (!on) {
        const dependants = catalogue.scopes.filter((s) => s.needs === scope).map((s) => s.scope);
        next = next.filter((s) => !dependants.includes(s));
      }
      return next;
    });
  };

  const submit = (e: FormEvent) => {
    e.preventDefault();
    create.mutate();
  };

  const sensitiveChosen = catalogue.scopes.filter((s) => s.sensitive && scopes.includes(s.scope));
  const created = create.data;

  return (
    <Dialog
      open={open}
      onClose={close}
      title={created ? "Data key created" : "Create a data key"}
      wide
      footer={
        created ? (
          <Button variant="primary" onClick={close}>
            I have stored the key
          </Button>
        ) : (
          <>
            <Button onClick={close}>Cancel</Button>
            <Button
              variant="primary"
              type="submit"
              form="create-data-key"
              loading={create.isPending}
              disabled={!name.trim() || purpose.trim().length < 10 || scopes.length === 0}
            >
              Create key
            </Button>
          </>
        )
      }
    >
      {created ? (
        <ShownOnce what="data key" value={created.key}>
          <p className="text-sm text-ink-2">
            Send it as <code className="font-mono text-xs">Authorization: Bearer {created.prefix}…</code> to{" "}
            <code className="font-mono text-xs">{catalogue.data_api_url}</code>. It expires on{" "}
            {formatDate(created.expires_at)}.
          </p>
        </ShownOnce>
      ) : (
        <form id="create-data-key" className="space-y-5" onSubmit={submit}>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Name" htmlFor="key-name" hint="Which system holds it, e.g. “Salesforce sync”.">
              <Input id="key-name" value={name} maxLength={100} onChange={(e) => setName(e.target.value)} />
            </Field>
            <Field
              label="Expires after"
              htmlFor="key-expiry"
              hint="Make a new key before then; the old one stops working."
            >
              <Select id="key-expiry" value={days} onChange={(e) => setDays(Number(e.target.value))}>
                {EXPIRY_CHOICES.filter((d) => d <= catalogue.max_key_days).map((d) => (
                  <option key={d} value={d}>
                    {d} days
                  </option>
                ))}
              </Select>
            </Field>
          </div>
          <Field
            label="Purpose"
            htmlFor="key-purpose"
            hint="What the data is used for. Recorded with the key and in the audit log; at least 10 characters."
          >
            <Textarea
              id="key-purpose"
              rows={2}
              value={purpose}
              maxLength={300}
              onChange={(e) => setPurpose(e.target.value)}
              placeholder="Nightly sync of enquiries and call outcomes into our admissions CRM"
            />
          </Field>
          <fieldset>
            <legend className="mb-2 text-sm font-medium text-ink">What it may read</legend>
            <div className="grid gap-3 sm:grid-cols-2">
              {catalogue.scopes.map((s) => (
                <Checkbox
                  key={s.scope}
                  checked={scopes.includes(s.scope)}
                  onChange={(e) => toggle(s.scope, e.target.checked)}
                  label={
                    <span className="inline-flex flex-wrap items-center gap-1.5">
                      <code className="font-mono text-xs">{s.scope}</code>
                      {s.sensitive && <Badge tone="amber">Sensitive</Badge>}
                    </span>
                  }
                  hint={s.description}
                />
              ))}
            </div>
          </fieldset>
          {sensitiveChosen.length > 0 && (
            <Notice tone="amber" title="This key can read personal data">
              Full phone numbers or call transcripts leave ReachLoop with this key. Grant them only to a system that
              needs them for the purpose above. People who opted out are always left out, and every read is recorded in
              the audit log.
            </Notice>
          )}
          <Field
            label="Allowed IP addresses (optional)"
            htmlFor="key-cidrs"
            hint="Your servers' public addresses or ranges, one per line, e.g. 203.0.113.10 or 198.51.100.0/24. Empty: any address."
          >
            <Textarea id="key-cidrs" rows={2} value={cidrs} onChange={(e) => setCidrs(e.target.value)} />
          </Field>
          {create.error ? <ErrorBox error={create.error} /> : null}
        </form>
      )}
    </Dialog>
  );
}

function ScopeList({ scopes, catalogue }: { scopes: string[]; catalogue: DataAccessCatalogue | undefined }) {
  const sensitive = new Set(catalogue?.scopes.filter((s) => s.sensitive).map((s) => s.scope));
  return (
    <div className="flex flex-wrap gap-1">
      {scopes.map((s) => (
        <Badge key={s} tone={sensitive.has(s) ? "amber" : "gray"}>
          {s}
        </Badge>
      ))}
    </div>
  );
}

function DataKeys({ catalogue }: { catalogue: DataAccessCatalogue }) {
  const keyList = useDataKeys();
  const queryClient = useQueryClient();
  const toast = useToast();
  const [creating, setCreating] = useState(false);
  const [revoking, setRevoking] = useState<DataKey | null>(null);
  const revoke = useMutation({
    mutationFn: (key: DataKey) => api.revokeDataKey(key.id),
    onSuccess: (key) => {
      void queryClient.invalidateQueries({ queryKey: keys.dataKeys });
      setRevoking(null);
      toast(`“${key.name}” revoked. It stopped working at once.`);
    },
  });

  return (
    <Card>
      <CardHeader
        title="Data keys"
        description={
          <>
            Let your own systems (CRM, ERP, data warehouse) read this workspace's data from{" "}
            <code className="font-mono text-xs">{catalogue.data_api_url}</code>. Each key reads only what its scopes
            allow, and stops working when it expires or is revoked.
          </>
        }
        actions={
          <Button variant="primary" icon={<Plus />} onClick={() => setCreating(true)}>
            Create data key
          </Button>
        }
      />
      {keyList.isLoading ? (
        <CardBody>
          <Spinner />
        </CardBody>
      ) : keyList.error ? (
        <CardBody>
          <ErrorBox error={keyList.error} />
        </CardBody>
      ) : keyList.data && keyList.data.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                <th scope="col">Key</th>
                <th scope="col">Scopes</th>
                <th scope="col">Status</th>
                <th scope="col">Expires</th>
                <th scope="col">Last used</th>
                <th scope="col">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {keyList.data.map((k) => (
                <tr key={k.id}>
                  <td className="max-w-80">
                    <div className="font-medium">{k.name}</div>
                    <div className="font-mono text-xs text-muted">{k.prefix}…</div>
                    <div className="mt-0.5 text-xs text-ink-2">{k.purpose}</div>
                    {k.allowed_cidrs.length > 0 && (
                      <div className="mt-0.5 text-xs text-muted">From {k.allowed_cidrs.join(", ")}</div>
                    )}
                  </td>
                  <td className="max-w-64">
                    <ScopeList scopes={k.scopes} catalogue={catalogue} />
                  </td>
                  <td>
                    <StatusBadge
                      status={k.status === "revoked" ? "cancelled" : k.status === "expired" ? "closed" : "active"}
                      label={k.status}
                    />
                  </td>
                  <td className="text-sm whitespace-nowrap">{formatDate(k.expires_at)}</td>
                  <td className="text-sm whitespace-nowrap">
                    {k.last_used_at ? formatRelative(k.last_used_at) : "Never"}
                  </td>
                  <td className="text-right">
                    {k.status === "active" && (
                      <Button size="sm" variant="danger" onClick={() => setRevoking(k)}>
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
        <EmptyState icon={<KeyRound />} title="No data keys yet">
          Create one for each system that reads your data, so each can be revoked on its own.
        </EmptyState>
      )}
      <CreateKeyDialog open={creating} onClose={() => setCreating(false)} catalogue={catalogue} />
      <ConfirmDialog
        open={revoking !== null}
        title="Revoke this data key?"
        confirmLabel="Revoke key"
        danger
        loading={revoke.isPending}
        onConfirm={() => revoking && revoke.mutate(revoking)}
        onCancel={() => setRevoking(null)}
      >
        <p>
          “{revoking?.name}” stops working at once. Any system still using it gets 401 errors until it is given a new
          key.
        </p>
        {revoke.error ? <ErrorBox error={revoke.error} /> : null}
      </ConfirmDialog>
    </Card>
  );
}

// --- Webhooks -----------------------------------------------------------------------------------

function EventTypePicker({
  catalogue,
  value,
  onChange,
}: {
  catalogue: DataAccessCatalogue;
  value: string[];
  onChange: (next: string[]) => void;
}) {
  const all = value.includes("*");
  return (
    <fieldset>
      <legend className="mb-2 text-sm font-medium text-ink">Events to send</legend>
      <Checkbox
        className="mb-3"
        checked={all}
        onChange={(e) => onChange(e.target.checked ? ["*"] : [])}
        label="Every event, including types added later"
      />
      <div className="grid gap-2 sm:grid-cols-2">
        {catalogue.event_types.map((t) => (
          <Checkbox
            key={t.type}
            disabled={all}
            checked={all || value.includes(t.type)}
            onChange={(e) => onChange(e.target.checked ? [...value, t.type] : value.filter((v) => v !== t.type))}
            label={<code className="font-mono text-xs">{t.type}</code>}
            hint={t.description}
          />
        ))}
      </div>
    </fieldset>
  );
}

function AddEndpointDialog({
  open,
  onClose,
  catalogue,
}: {
  open: boolean;
  onClose: () => void;
  catalogue: DataAccessCatalogue;
}) {
  const queryClient = useQueryClient();
  const [url, setUrl] = useState("");
  const [description, setDescription] = useState("");
  const [types, setTypes] = useState<string[]>([]);
  const create = useMutation({
    mutationFn: () =>
      api.createWebhookEndpoint({ url: url.trim(), description: description.trim() || null, event_types: types }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: keys.webhookEndpoints }),
  });
  const close = () => {
    setUrl("");
    setDescription("");
    setTypes([]);
    create.reset();
    onClose();
  };
  const created = create.data;
  return (
    <Dialog
      open={open}
      onClose={close}
      wide
      title={created ? "Webhook endpoint added" : "Add a webhook endpoint"}
      footer={
        created ? (
          <Button variant="primary" onClick={close}>
            I have stored the secret
          </Button>
        ) : (
          <>
            <Button onClick={close}>Cancel</Button>
            <Button
              variant="primary"
              type="submit"
              form="add-endpoint"
              loading={create.isPending}
              disabled={!url.trim() || types.length === 0}
            >
              Add endpoint
            </Button>
          </>
        )
      }
    >
      {created ? (
        <ShownOnce what="signing secret" value={created.secret}>
          <p className="text-sm text-ink-2">
            Check the <code className="font-mono text-xs">ReachLoop-Signature</code> header of every request with it
            before you trust the request. Use “Send test” to try your receiver.
          </p>
        </ShownOnce>
      ) : (
        <form
          id="add-endpoint"
          className="space-y-5"
          onSubmit={(e) => {
            e.preventDefault();
            create.mutate();
          }}
        >
          <Field
            label="URL"
            htmlFor="endpoint-url"
            hint="A public HTTPS address on your server. Requests carry ids only, never personal data: your server fetches the details with a data key."
          >
            <Input
              id="endpoint-url"
              type="url"
              value={url}
              maxLength={500}
              placeholder="https://crm.example.edu/hooks/reachloop"
              onChange={(e) => setUrl(e.target.value)}
            />
          </Field>
          <Field label="Description (optional)" htmlFor="endpoint-description">
            <Input
              id="endpoint-description"
              value={description}
              maxLength={200}
              onChange={(e) => setDescription(e.target.value)}
            />
          </Field>
          <EventTypePicker catalogue={catalogue} value={types} onChange={setTypes} />
          {create.error ? <ErrorBox error={create.error} /> : null}
        </form>
      )}
    </Dialog>
  );
}

function Deliveries({ endpointId }: { endpointId: string }) {
  const deliveries = useWebhookDeliveries(endpointId);
  if (deliveries.isLoading) return <Spinner />;
  if (deliveries.error) return <ErrorBox error={deliveries.error} />;
  if (!deliveries.data?.length) return <p className="text-sm text-muted">Nothing sent yet.</p>;
  return (
    <div className="overflow-x-auto">
      <table className="table">
        <thead>
          <tr>
            <th scope="col">Event</th>
            <th scope="col">Status</th>
            <th scope="col">Attempts</th>
            <th scope="col">Last answer</th>
            <th scope="col">When</th>
          </tr>
        </thead>
        <tbody>
          {deliveries.data.map((d) => (
            <tr key={d.id}>
              <td>
                <code className="font-mono text-xs">{d.event_type}</code>
                <div className="font-mono text-xs text-muted">{d.event_id}</div>
              </td>
              <td>
                <StatusBadge status={d.status === "delivered" ? "done" : d.status} label={d.status} />
              </td>
              <td className="tabular-nums">{d.attempts}</td>
              <td className="text-sm">
                {d.last_error ?? (d.last_status_code ? `HTTP ${d.last_status_code}` : "None")}
              </td>
              <td className="text-sm whitespace-nowrap">
                {d.delivered_at
                  ? formatDateTime(d.delivered_at)
                  : d.next_attempt_at
                    ? `Retry ${formatRelative(d.next_attempt_at)}`
                    : formatDateTime(d.created_at)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function EndpointRow({ endpoint }: { endpoint: WebhookEndpoint }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [showDeliveries, setShowDeliveries] = useState(false);
  const [removing, setRemoving] = useState(false);
  const [secret, setSecret] = useState<string | null>(null);
  const refresh = () => void queryClient.invalidateQueries({ queryKey: keys.webhookEndpoints });
  const test = useMutation({
    mutationFn: () => api.testWebhookEndpoint(endpoint.id),
    onSuccess: (r) =>
      toast(r.ok ? `Your receiver answered ${r.status_code} in ${r.duration_ms} ms.` : `Test failed: ${r.error}`),
  });
  const toggle = useMutation({
    mutationFn: () => api.updateWebhookEndpoint(endpoint.id, { enabled: endpoint.status !== "active" }),
    onSuccess: refresh,
  });
  const rotate = useMutation({
    mutationFn: () => api.rotateWebhookSecret(endpoint.id),
    onSuccess: (r) => {
      setSecret(r.secret);
      refresh();
    },
  });
  const remove = useMutation({
    mutationFn: () => api.deleteWebhookEndpoint(endpoint.id),
    onSuccess: () => {
      setRemoving(false);
      refresh();
      toast("Endpoint removed.");
    },
  });
  const error = test.error ?? toggle.error ?? rotate.error;
  return (
    <li className="space-y-3 px-5 py-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-mono text-sm break-all">{endpoint.url}</span>
            <StatusBadge status={endpoint.status} />
          </div>
          {endpoint.description && <p className="mt-0.5 text-sm text-ink-2">{endpoint.description}</p>}
          <p className="mt-1 text-xs text-muted">
            {endpoint.event_types.includes("*") ? "Every event" : endpoint.event_types.join(", ")}. Added by{" "}
            {actorName(endpoint.created_by)}. Last success{" "}
            {endpoint.last_success_at ? formatRelative(endpoint.last_success_at) : "never"}
            {endpoint.consecutive_failures > 0 && `. ${endpoint.consecutive_failures} failures in a row`}
          </p>
          {endpoint.disabled_reason && <p className="mt-1 text-xs text-error">{endpoint.disabled_reason}</p>}
          {endpoint.secret_rotating_until && (
            <p className="mt-1 text-xs text-muted">
              The previous secret also signs until {formatDateTime(endpoint.secret_rotating_until)}.
            </p>
          )}
        </div>
        <div className="flex flex-wrap gap-2">
          <Button size="sm" icon={<Send />} loading={test.isPending} onClick={() => test.mutate()}>
            Send test
          </Button>
          <Button size="sm" onClick={() => setShowDeliveries((v) => !v)} aria-expanded={showDeliveries}>
            Deliveries
          </Button>
          <Button size="sm" loading={rotate.isPending} onClick={() => rotate.mutate()}>
            Rotate secret
          </Button>
          <Button size="sm" loading={toggle.isPending} onClick={() => toggle.mutate()}>
            {endpoint.status === "active" ? "Pause" : "Resume"}
          </Button>
          <Button size="sm" variant="danger" onClick={() => setRemoving(true)}>
            Remove
          </Button>
        </div>
      </div>
      {error ? <ErrorBox error={error} /> : null}
      {showDeliveries && <Deliveries endpointId={endpoint.id} />}
      <Dialog
        open={secret !== null}
        onClose={() => setSecret(null)}
        title="New signing secret"
        footer={
          <Button variant="primary" onClick={() => setSecret(null)}>
            I have stored the secret
          </Button>
        }
      >
        {secret && (
          <ShownOnce what="signing secret" value={secret}>
            <p className="text-sm text-ink-2">
              For the next 24 hours each request carries signatures from both the old and the new secret, so you can
              switch your receiver without missing events.
            </p>
          </ShownOnce>
        )}
      </Dialog>
      <ConfirmDialog
        open={removing}
        title="Remove this endpoint?"
        confirmLabel="Remove endpoint"
        danger
        loading={remove.isPending}
        onConfirm={() => remove.mutate()}
        onCancel={() => setRemoving(false)}
      >
        <p>Events waiting to be sent to it are dropped. Your systems can still catch up from the event feed.</p>
        {remove.error ? <ErrorBox error={remove.error} /> : null}
      </ConfirmDialog>
    </li>
  );
}

function Webhooks({ catalogue }: { catalogue: DataAccessCatalogue }) {
  const endpoints = useWebhookEndpoints();
  const [adding, setAdding] = useState(false);
  return (
    <Card>
      <CardHeader
        title="Webhooks"
        description="Be told when a call ends, an outcome is ready, a visit is booked or someone opts out, instead of polling. Each request is signed and carries ids only."
        actions={
          <Button variant="primary" icon={<Plus />} onClick={() => setAdding(true)}>
            Add endpoint
          </Button>
        }
      />
      {endpoints.isLoading ? (
        <CardBody>
          <Spinner />
        </CardBody>
      ) : endpoints.error ? (
        <CardBody>
          <ErrorBox error={endpoints.error} />
        </CardBody>
      ) : endpoints.data && endpoints.data.length > 0 ? (
        <ul className="divide-y divide-rule">
          {endpoints.data.map((e) => (
            <EndpointRow key={e.id} endpoint={e} />
          ))}
        </ul>
      ) : (
        <EmptyState icon={<Webhook />} title="No webhook endpoints" />
      )}
      <AddEndpointDialog open={adding} onClose={() => setAdding(false)} catalogue={catalogue} />
    </Card>
  );
}

export function DataSharing() {
  const catalogue = useDataAccessCatalogue();
  if (catalogue.isLoading) return <Spinner />;
  if (catalogue.error) return <ErrorBox error={catalogue.error} />;
  return (
    <div className="space-y-6">
      <Notice tone="blue" title="Sharing your data safely">
        Data keys are for servers, not people: keep each in a secret manager, give it the fewest scopes it needs, and
        make one key per system so you can revoke one without stopping the others. Full phone numbers and transcripts
        are sensitive scopes: people who opted out are always left out, and every read is in the audit log.
      </Notice>
      <DataKeys catalogue={catalogue.data!} />
      <Webhooks catalogue={catalogue.data!} />
    </div>
  );
}
