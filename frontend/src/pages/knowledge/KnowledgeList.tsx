import { useMutation, useQueryClient } from "@tanstack/react-query";
import { BookOpen, Plus } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router";
import { api } from "../../api/endpoints";
import { keys, useKnowledgeSets } from "../../api/queries";
import { ErrorBox } from "../../components/feedback";
import {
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
import { actorName, formatDate, formatDateTime } from "../../lib/format";

export function KnowledgeList() {
  const sets = useKnowledgeSets();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [name, setName] = useState("");
  const create = useMutation({
    mutationFn: () => api.createKnowledgeSet(name.trim()),
    onSuccess: (set) => {
      queryClient.invalidateQueries({ queryKey: keys.knowledgeSets });
      void navigate(`/knowledge/${set.id}`);
    },
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }

  return (
    <>
      <PageHeader
        title="Knowledge"
        description="The agent answers questions only from an approved knowledge set: your documents, and the fact sheet you check and approve."
        actions={
          <Button variant="primary" icon={<Plus className="size-4" />} onClick={() => setOpen(true)}>
            New knowledge set
          </Button>
        }
      />
      <Card>
        {sets.isLoading ? (
          <Spinner />
        ) : sets.error ? (
          <CardBody>
            <ErrorBox error={sets.error} />
          </CardBody>
        ) : sets.data?.length ? (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Version</th>
                  <th>Status</th>
                  <th>Approved</th>
                  <th>Created</th>
                </tr>
              </thead>
              <tbody>
                {sets.data.map((set) => (
                  <tr key={set.id} className="hover:bg-slate-50">
                    <td>
                      <Link to={`/knowledge/${set.id}`} className="font-medium text-slate-900 hover:text-brand-700">
                        {set.name}
                      </Link>
                    </td>
                    <td className="text-slate-600">v{set.version}</td>
                    <td>
                      <StatusBadge status={set.status} />
                    </td>
                    <td className="text-slate-600">
                      {set.approved_at ? (
                        <>
                          {formatDateTime(set.approved_at)}
                          <div className="text-xs text-slate-500" title={set.approved_by ?? undefined}>
                            {actorName(set.approved_by)}
                          </div>
                        </>
                      ) : (
                        "—"
                      )}
                    </td>
                    <td className="text-slate-500">{formatDate(set.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState
            icon={<BookOpen className="size-8" />}
            title="No knowledge yet"
            action={
              <Button variant="primary" onClick={() => setOpen(true)}>
                Create a knowledge set
              </Button>
            }
          >
            Upload fee sheets, brochures, admission rules and transport routes. We draft a fact sheet from them for you
            to check.
          </EmptyState>
        )}
      </Card>

      <Dialog
        open={open}
        onClose={() => setOpen(false)}
        title="New knowledge set"
        footer={
          <>
            <Button onClick={() => setOpen(false)}>Cancel</Button>
            <Button
              variant="primary"
              type="submit"
              form="new-knowledge"
              loading={create.isPending}
              disabled={!name.trim()}
            >
              Create
            </Button>
          </>
        }
      >
        <form id="new-knowledge" onSubmit={submit} className="space-y-4">
          <Field label="Name" htmlFor="knowledge-name" hint="For example the academic year or the campus it covers.">
            <Input
              id="knowledge-name"
              value={name}
              maxLength={200}
              onChange={(e) => setName(e.target.value)}
              placeholder="2027–28 admissions"
              autoFocus
              required
            />
          </Field>
          {create.error ? <ErrorBox error={create.error} /> : null}
        </form>
      </Dialog>
    </>
  );
}
