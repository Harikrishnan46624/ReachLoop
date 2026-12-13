import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Megaphone, Plus } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { api } from "../../api/endpoints";
import { keys, useCampaigns, useTemplates } from "../../api/queries";
import { ErrorBox } from "../../components/feedback";
import {
  Badge,
  Button,
  Card,
  CardBody,
  Dialog,
  EmptyState,
  Field,
  Input,
  PageHeader,
  Spinner,
  StatusBadge,
} from "../../components/ui";
import { cn } from "../../lib/cn";
import { formatDate, formatRelative, humanize } from "../../lib/format";

function NewCampaignDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const templates = useTemplates();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [name, setName] = useState("");
  const [picked, setTemplateKey] = useState("");
  // The first template is chosen until the person picks another.
  const templateKey = picked || templates.data?.[0]?.key || "";

  const create = useMutation({
    mutationFn: () => api.createCampaign({ name: name.trim(), template_key: templateKey }),
    onSuccess: (campaign) => {
      queryClient.invalidateQueries({ queryKey: keys.campaigns });
      void navigate(`/campaigns/${campaign.id}?tab=setup`);
    },
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="New campaign"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button
            variant="primary"
            type="submit"
            form="new-campaign"
            loading={create.isPending}
            disabled={!name.trim() || !templateKey}
          >
            Create draft
          </Button>
        </>
      }
    >
      <form id="new-campaign" onSubmit={submit} className="space-y-4">
        <Field label="Campaign name" htmlFor="campaign-name" hint="For your team only; callers never hear it.">
          <Input
            id="campaign-name"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="2027–28 intake, Grade 1 enquiries"
            maxLength={200}
            required
            autoFocus
          />
        </Field>
        <fieldset>
          <legend className="mb-1 text-sm font-medium text-slate-700">Start from a template</legend>
          {templates.isLoading ? (
            <Spinner />
          ) : templates.error ? (
            <ErrorBox error={templates.error} />
          ) : (
            <div className="space-y-2">
              {templates.data?.map((t) => (
                <label
                  key={t.key}
                  className={cn(
                    "flex cursor-pointer gap-3 rounded-md border p-3",
                    templateKey === t.key ? "border-brand-600 bg-brand-50" : "border-slate-200 hover:bg-slate-50",
                  )}
                >
                  <input
                    type="radio"
                    name="template"
                    value={t.key}
                    checked={templateKey === t.key}
                    onChange={() => setTemplateKey(t.key)}
                    className="mt-1 accent-brand-700"
                  />
                  <span>
                    <span className="font-medium text-slate-900">{t.title}</span>{" "}
                    <span className="text-xs text-slate-500">v{t.version}</span>
                    <span className="mt-0.5 block text-sm text-slate-600">{t.description}</span>
                  </span>
                </label>
              ))}
            </div>
          )}
        </fieldset>
        <p className="text-xs text-slate-500">
          The draft starts with the template's script, outcomes and follow-ups. Nothing is called until you publish and
          start the campaign.
        </p>
        {create.error ? <ErrorBox error={create.error} /> : null}
      </form>
    </Dialog>
  );
}

export function CampaignList() {
  const campaigns = useCampaigns();
  const [params, setParams] = useSearchParams();
  const [open, setOpen] = useState(params.get("new") === "1");

  function close() {
    setOpen(false);
    if (params.has("new")) {
      setParams(
        (current) => {
          current.delete("new");
          return current;
        },
        { replace: true },
      );
    }
  }

  return (
    <>
      <PageHeader
        title="Campaigns"
        description="Each campaign calls one list of contacts with one script, then runs its follow-up playbook."
        actions={
          <Button variant="primary" icon={<Plus className="size-4" />} onClick={() => setOpen(true)}>
            New campaign
          </Button>
        }
      />
      <Card>
        {campaigns.isLoading ? (
          <Spinner />
        ) : campaigns.error ? (
          <CardBody>
            <ErrorBox error={campaigns.error} />
          </CardBody>
        ) : campaigns.data?.length ? (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Status</th>
                  <th>Type</th>
                  <th>Published</th>
                  <th>Template</th>
                  <th>Created</th>
                  <th>Updated</th>
                </tr>
              </thead>
              <tbody>
                {campaigns.data.map((c) => (
                  <tr key={c.id} className="hover:bg-slate-50">
                    <td>
                      <Link to={`/campaigns/${c.id}`} className="font-medium text-slate-900 hover:text-brand-700">
                        {c.name}
                      </Link>
                    </td>
                    <td>
                      <StatusBadge status={c.status} />
                    </td>
                    <td className="text-slate-600">{humanize(c.campaign_type)}</td>
                    <td>
                      {c.current_version ? (
                        <Badge tone="blue">v{c.current_version}</Badge>
                      ) : (
                        <span className="text-slate-400">Not yet</span>
                      )}
                    </td>
                    <td className="text-slate-600">
                      {humanize(c.template_key)} <span className="text-xs text-slate-400">v{c.template_version}</span>
                    </td>
                    <td className="text-slate-500">{formatDate(c.created_at)}</td>
                    <td className="text-slate-500">{formatRelative(c.updated_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState
            icon={<Megaphone className="size-8" />}
            title="No campaigns yet"
            action={
              <Button variant="primary" onClick={() => setOpen(true)}>
                Create your first campaign
              </Button>
            }
          >
            Start from a template, upload your enquiry list, and publish when the checks pass.
          </EmptyState>
        )}
      </Card>
      <NewCampaignDialog open={open} onClose={close} />
    </>
  );
}
