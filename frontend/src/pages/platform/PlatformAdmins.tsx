// Platform > Platform admins: who can run the whole platform. A new admin's key is shown once;
// an admin cannot revoke their own key, so the platform always keeps at least one.

import { useMutation } from "@tanstack/react-query";
import { Plus, ShieldCheck } from "lucide-react";
import { useState, type FormEvent } from "react";
import {
  platformApi,
  usePlatformAdmins,
  usePlatformMe,
  type PlatformAdmin,
  type PlatformAdminCreated,
} from "../../api/platform";
import { ErrorBox, useToast } from "../../components/feedback";
import { ShownOnce } from "../../components/secrets";
import {
  Badge,
  Button,
  Card,
  CardBody,
  ConfirmDialog,
  Dialog,
  EmptyState,
  Field,
  Input,
  Notice,
  PageHeader,
  Spinner,
  StatusBadge,
  Textarea,
} from "../../components/ui";
import { formatDateTime, formatRelative } from "../../lib/format";
import { platformActor, useRefreshPlatform } from "./parts";

function AddAdminDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const refresh = useRefreshPlatform();
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [cidrs, setCidrs] = useState("");
  const [created, setCreated] = useState<PlatformAdminCreated | null>(null);
  const add = useMutation({
    mutationFn: () =>
      platformApi.addAdmin({
        name: name.trim(),
        email: email.trim() || null,
        allowed_cidrs: cidrs
          .split(/[\s,]+/)
          .map((c) => c.trim())
          .filter(Boolean),
      }),
    onSuccess: (admin) => {
      setCreated(admin);
      void refresh();
    },
  });

  function close() {
    setName("");
    setEmail("");
    setCidrs("");
    setCreated(null);
    add.reset();
    onClose();
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    add.mutate();
  }

  return (
    <Dialog
      open={open}
      onClose={close}
      title={created ? `${created.name} can now run the platform` : "Add a platform admin"}
      footer={
        created ? (
          <Button onClick={close}>Done</Button>
        ) : (
          <>
            <Button onClick={close} disabled={add.isPending}>
              Cancel
            </Button>
            <Button variant="primary" type="submit" form="add-admin" loading={add.isPending}>
              Add admin
            </Button>
          </>
        )
      }
    >
      {created ? (
        <ShownOnce what="platform key" value={created.key}>
          <p className="text-sm text-ink-2">
            This key controls every workspace. Hand it over in person or through a password manager.
          </p>
        </ShownOnce>
      ) : (
        <form id="add-admin" onSubmit={submit} className="space-y-4">
          <Notice tone="amber">
            A platform admin can open any school's workspace, move money and pause the platform. Add only people who run
            ReachLoop.
          </Notice>
          <Field label="Name" htmlFor="admin-name">
            <Input
              id="admin-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              required
              minLength={2}
              maxLength={100}
            />
          </Field>
          <Field label="Email (optional)" htmlFor="admin-email">
            <Input
              id="admin-email"
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              maxLength={320}
            />
          </Field>
          <Field
            label="Allowed addresses (optional)"
            htmlFor="admin-cidrs"
            hint="IP ranges the key works from, one per line, e.g. 203.0.113.0/24. Empty: anywhere."
          >
            <Textarea
              id="admin-cidrs"
              value={cidrs}
              onChange={(e) => setCidrs(e.target.value)}
              className="font-mono text-xs"
            />
          </Field>
          {add.error ? <ErrorBox error={add.error} /> : null}
        </form>
      )}
    </Dialog>
  );
}

export function PlatformAdmins() {
  const admins = usePlatformAdmins();
  const me = usePlatformMe();
  const refresh = useRefreshPlatform();
  const toast = useToast();
  const [adding, setAdding] = useState(false);
  const [revoking, setRevoking] = useState<PlatformAdmin | null>(null);
  const revoke = useMutation({
    mutationFn: (admin: PlatformAdmin) => platformApi.revokeAdmin(admin.id),
    onSuccess: (admin) => {
      void refresh();
      toast(`${admin.name} can no longer sign in.`);
      setRevoking(null);
    },
  });

  return (
    <>
      <PageHeader
        title="Platform admins"
        description="People who run every workspace. Each signs in with their own platform key (rlp_…)."
        actions={
          <Button variant="primary" icon={<Plus />} onClick={() => setAdding(true)}>
            Add admin
          </Button>
        }
      />
      <Card>
        {admins.isLoading ? (
          <Spinner />
        ) : admins.error ? (
          <CardBody>
            <ErrorBox error={admins.error} />
          </CardBody>
        ) : admins.data?.length ? (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Key</th>
                  <th>Status</th>
                  <th>Allowed from</th>
                  <th>Last used</th>
                  <th>Added</th>
                  <th>
                    <span className="sr-only">Actions</span>
                  </th>
                </tr>
              </thead>
              <tbody>
                {admins.data.map((admin) => (
                  <tr key={admin.id}>
                    <td>
                      <div className="font-medium text-ink">
                        {admin.name} {admin.id === me.data?.id && <Badge tone="teal">You</Badge>}
                      </div>
                      {admin.email && <div className="text-xs text-muted">{admin.email}</div>}
                    </td>
                    <td className="font-mono text-xs">{admin.prefix}…</td>
                    <td>
                      <StatusBadge status={admin.status === "active" ? "active" : "cancelled"} label={admin.status} />
                    </td>
                    <td className="font-mono text-xs">
                      {admin.allowed_cidrs.length ? admin.allowed_cidrs.join(", ") : "Anywhere"}
                    </td>
                    <td className="text-muted">{admin.last_used_at ? formatRelative(admin.last_used_at) : "Never"}</td>
                    <td className="whitespace-nowrap text-muted">
                      {formatDateTime(admin.created_at)}
                      {admin.created_by && <div className="text-xs">{platformActor(admin.created_by)}</div>}
                    </td>
                    <td className="text-right">
                      {admin.status === "active" && admin.id !== me.data?.id && (
                        <Button size="sm" variant="ghost" onClick={() => setRevoking(admin)}>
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
          <EmptyState icon={<ShieldCheck />} title="No platform admins" />
        )}
      </Card>
      <AddAdminDialog open={adding} onClose={() => setAdding(false)} />
      <ConfirmDialog
        open={revoking !== null}
        danger
        title={`Revoke ${revoking?.name ?? "this admin"}'s key?`}
        confirmLabel="Revoke key"
        loading={revoke.isPending}
        onCancel={() => {
          setRevoking(null);
          revoke.reset();
        }}
        onConfirm={() => revoking && revoke.mutate(revoking)}
      >
        <p>They are signed out at once. To give them access again, add them as a new admin.</p>
        {revoke.error ? <ErrorBox error={revoke.error} className="mt-4" /> : null}
      </ConfirmDialog>
    </>
  );
}
