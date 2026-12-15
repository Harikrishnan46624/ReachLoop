import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CheckCircle2, FileText, Plus, Search, Sparkles, Trash2, Upload } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { api } from "../../api/endpoints";
import { keys, useKnowledgeSet, useWorkspace } from "../../api/queries";
import { FACT_CATEGORIES, type Fact, type KnowledgeSetDetail } from "../../api/types";
import { ErrorBox, useToast } from "../../components/feedback";
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  ConfirmDialog,
  EmptyState,
  Field,
  Input,
  Notice,
  PageHeader,
  Select,
  Spinner,
  StatusBadge,
  Textarea,
} from "../../components/ui";
import { actorName, formatBytes, formatDateTime, formatInr, humanize } from "../../lib/format";
import { useDraftState } from "../campaigns/setupParts";

const ACCEPT = ".pdf,.docx,.xlsx,.csv,.txt,.md";

function Documents({ set, editable }: { set: KnowledgeSetDetail; editable: boolean }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const input = useRef<HTMLInputElement>(null);
  const [removing, setRemoving] = useState<string | null>(null);
  const refresh = () => queryClient.invalidateQueries({ queryKey: keys.knowledgeSet(set.id) });

  const upload = useMutation({
    mutationFn: async (files: File[]) => {
      for (const file of files) await api.uploadDocument(set.id, file);
      return files.length;
    },
    onSuccess: (count) => toast(`${count} document${count === 1 ? "" : "s"} added.`),
    onSettled: refresh,
  });
  const remove = useMutation({
    mutationFn: (documentId: string) => api.deleteDocument(set.id, documentId),
    onSuccess: () => {
      toast("Document removed.");
      setRemoving(null);
    },
    onSettled: refresh,
  });
  const doc = set.documents.find((d) => d.id === removing);

  return (
    <Card>
      <CardHeader
        title="Documents"
        description="PDF, Word, Excel, CSV, text or Markdown. They are split into passages the agent can look up during a call."
        actions={
          editable && (
            <>
              <Button
                size="sm"
                icon={<Upload className="size-3.5" />}
                onClick={() => input.current?.click()}
                loading={upload.isPending}
              >
                Upload
              </Button>
              <input
                ref={input}
                type="file"
                multiple
                accept={ACCEPT}
                className="hidden"
                onChange={(e) => {
                  const files = Array.from(e.target.files ?? []);
                  e.target.value = "";
                  if (files.length) upload.mutate(files);
                }}
              />
            </>
          )
        }
      />
      {upload.error ? (
        <CardBody>
          <ErrorBox error={upload.error} title="A document was not added" />
        </CardBody>
      ) : null}
      {set.documents.length ? (
        <ul className="divide-y divide-rule">
          {set.documents.map((d) => (
            <li key={d.id} className="flex items-center gap-3 px-5 py-3 text-sm">
              <FileText className="size-4 shrink-0 text-muted" aria-hidden />
              <div className="min-w-0 flex-1">
                <div className="truncate font-medium text-ink">{d.filename}</div>
                <div className="flex flex-wrap gap-x-4 text-xs text-muted">
                  <span>{formatBytes(d.size_bytes)}</span>
                  <span>{d.chunk_count} passages</span>
                  <span>{formatDateTime(d.created_at)}</span>
                </div>
              </div>
              {editable && (
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label={`Remove ${d.filename}`}
                  icon={<Trash2 className="size-3.5" />}
                  onClick={() => setRemoving(d.id)}
                />
              )}
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState title="No documents yet">Upload the fee sheet, prospectus and admission rules first.</EmptyState>
      )}
      <ConfirmDialog
        open={Boolean(removing)}
        title="Remove this document?"
        confirmLabel="Remove"
        danger
        loading={remove.isPending}
        onConfirm={() => removing && remove.mutate(removing)}
        onCancel={() => setRemoving(null)}
      >
        <p>
          <strong>{doc?.filename}</strong> and its passages leave this draft. Facts already drafted from it stay on the
          fact sheet until you edit them.
        </p>
        {remove.error ? <ErrorBox error={remove.error} className="mt-3" /> : null}
      </ConfirmDialog>
    </Card>
  );
}

function blankFact(): Fact {
  return { category: "other", topic: "", statement: "", source: null, source_chunk_id: null };
}

function FactSheetEditor({ set, editable }: { set: KnowledgeSetDetail; editable: boolean }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const workspace = useWorkspace();
  const facts = useDraftState<Fact[]>(set.fact_sheet?.facts ?? []);
  const [institution, setInstitution] = useState("");
  const [confirmRegenerate, setConfirmRegenerate] = useState(false);
  const generated = set.fact_sheet?.generated;
  const dropped = Array.isArray(generated?.dropped) ? generated.dropped.length : 0;

  const generate = useMutation({
    mutationFn: () => api.generateFactSheet(set.id, (institution || workspace.data?.name || "").trim()),
    onSuccess: (updated) => {
      queryClient.setQueryData(keys.knowledgeSet(set.id), updated);
      facts.saved();
      setConfirmRegenerate(false);
      toast(`${updated.fact_sheet?.facts.length ?? 0} facts drafted. Check each one before approving.`);
    },
  });
  const save = useMutation({
    mutationFn: () =>
      api.updateFactSheet(
        set.id,
        facts.value.map((f) => ({ ...f, topic: f.topic.trim(), statement: f.statement.trim() })),
      ),
    onSuccess: (updated) => {
      queryClient.setQueryData(keys.knowledgeSet(set.id), updated);
      facts.saved();
      toast("Fact sheet saved.");
    },
  });

  const update = (i: number, patch: Partial<Fact>) =>
    facts.set((list) => list.map((f, j) => (j === i ? { ...f, ...patch } : f)));
  const hasFacts = (set.fact_sheet?.facts.length ?? 0) > 0;

  return (
    <Card>
      <CardHeader
        title="Fact sheet"
        description="The figures and facts the agent may quote. A drafted fact whose figures are not in its source passage is dropped, so check what remains and add what is missing."
        actions={
          editable &&
          set.documents.length > 0 &&
          hasFacts && (
            <Button
              size="sm"
              variant="ghost"
              icon={<Sparkles className="size-3.5" />}
              onClick={() => setConfirmRegenerate(true)}
            >
              Draft again
            </Button>
          )
        }
      />
      {!hasFacts && editable && (
        <CardBody className="space-y-3 border-b border-rule">
          {set.documents.length ? (
            <form
              className="flex flex-wrap items-end gap-3"
              onSubmit={(e: FormEvent) => {
                e.preventDefault();
                generate.mutate();
              }}
            >
              <Field
                label="Institution name"
                htmlFor="fact-institution"
                className="min-w-64 flex-1"
                hint="Used to keep facts about this institution only."
              >
                <Input
                  id="fact-institution"
                  value={institution}
                  placeholder={workspace.data?.name}
                  maxLength={200}
                  onChange={(e) => setInstitution(e.target.value)}
                />
              </Field>
              <Button
                type="submit"
                variant="primary"
                icon={<Sparkles className="size-4" />}
                loading={generate.isPending}
                disabled={!(institution || workspace.data?.name)}
              >
                Draft from documents
              </Button>
            </form>
          ) : (
            <p className="text-sm text-muted">
              Upload documents first, then draft the fact sheet from them, or write facts by hand below.
            </p>
          )}
          {generate.isPending && (
            <p className="text-xs text-muted">Reading every document. This can take a minute or two.</p>
          )}
          {generate.error ? <ErrorBox error={generate.error} title="The fact sheet was not drafted" /> : null}
        </CardBody>
      )}
      {generated && (
        <CardBody className="border-b border-rule py-2 text-xs text-muted">
          Drafted by {generated.model ?? "the model"}
          {generated.cost_inr && ` for ${formatInr(generated.cost_inr)}`}
          {dropped > 0 &&
            ` · ${dropped} drafted fact${dropped === 1 ? " was" : "s were"} dropped because a figure was not in its source`}
          {set.fact_sheet?.edited_by && ` · edited by ${actorName(set.fact_sheet.edited_by)}`}
        </CardBody>
      )}

      {facts.value.length ? (
        <div className="overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                <th className="w-36">Category</th>
                <th className="w-48">Topic</th>
                <th>Statement</th>
                <th className="w-40">Source</th>
                {editable && (
                  <th className="w-10">
                    <span className="sr-only">Actions</span>
                  </th>
                )}
              </tr>
            </thead>
            <tbody>
              {facts.value.map((fact, i) => (
                <tr key={i}>
                  <td>
                    {editable ? (
                      <Select
                        aria-label="Category"
                        value={fact.category}
                        onChange={(e) => update(i, { category: e.target.value as Fact["category"] })}
                      >
                        {FACT_CATEGORIES.map((c) => (
                          <option key={c} value={c}>
                            {humanize(c)}
                          </option>
                        ))}
                      </Select>
                    ) : (
                      humanize(fact.category)
                    )}
                  </td>
                  <td>
                    {editable ? (
                      <Input
                        aria-label="Topic"
                        value={fact.topic}
                        maxLength={120}
                        onChange={(e) => update(i, { topic: e.target.value })}
                      />
                    ) : (
                      fact.topic
                    )}
                  </td>
                  <td>
                    {editable ? (
                      <Textarea
                        aria-label="Statement"
                        rows={2}
                        className="min-h-0"
                        value={fact.statement}
                        maxLength={400}
                        onChange={(e) => update(i, { statement: e.target.value })}
                      />
                    ) : (
                      fact.statement
                    )}
                  </td>
                  <td className="text-xs text-muted">{fact.source ?? "Added by hand"}</td>
                  {editable && (
                    <td>
                      <Button
                        size="sm"
                        variant="ghost"
                        aria-label="Remove fact"
                        icon={<Trash2 className="size-3.5" />}
                        onClick={() => facts.set((list) => list.filter((_, j) => j !== i))}
                      />
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        !editable && <EmptyState title="No facts">This set has no fact sheet.</EmptyState>
      )}

      {editable && (
        <>
          {save.error ? (
            <CardBody>
              <ErrorBox error={save.error} title="The fact sheet was not saved" />
            </CardBody>
          ) : null}
          <div className="flex items-center gap-2 border-t border-rule bg-paper-2 px-5 py-3">
            <Button
              size="sm"
              variant="ghost"
              icon={<Plus className="size-3.5" />}
              onClick={() => facts.set((list) => [...list, blankFact()])}
            >
              Add a fact
            </Button>
            {facts.dirty && <span className="ml-auto text-xs text-warning">Unsaved changes</span>}
            <Button
              size="sm"
              variant="ghost"
              className={facts.dirty ? "" : "ml-auto"}
              disabled={!facts.dirty || save.isPending}
              onClick={facts.reset}
            >
              Discard
            </Button>
            <Button
              size="sm"
              variant="primary"
              disabled={!facts.dirty}
              loading={save.isPending}
              onClick={() => save.mutate()}
            >
              Save facts
            </Button>
          </div>
        </>
      )}

      <ConfirmDialog
        open={confirmRegenerate}
        title="Draft the fact sheet again?"
        confirmLabel="Replace the facts"
        danger
        loading={generate.isPending}
        onConfirm={() => generate.mutate()}
        onCancel={() => setConfirmRegenerate(false)}
      >
        <p>The current facts, including your edits, are replaced by a new draft from the documents.</p>
        <Field label="Institution name" htmlFor="fact-institution-again" className="mt-3">
          <Input
            id="fact-institution-again"
            value={institution}
            placeholder={workspace.data?.name}
            onChange={(e) => setInstitution(e.target.value)}
          />
        </Field>
        {generate.isPending && <p className="mt-2 text-xs text-muted">This can take a minute or two.</p>}
        {generate.error ? <ErrorBox error={generate.error} className="mt-3" /> : null}
      </ConfirmDialog>
    </Card>
  );
}

function SearchTester({ setId }: { setId: string }) {
  const [query, setQuery] = useState("");
  const search = useMutation({ mutationFn: (q: string) => api.searchKnowledge(setId, q) });
  return (
    <Card>
      <CardHeader
        title="Try a question"
        description="The passages the agent's lookup would get for a parent's question."
      />
      <CardBody className="space-y-4">
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (query.trim().length >= 2) search.mutate(query.trim());
          }}
        >
          <Input
            aria-label="Question"
            value={query}
            maxLength={200}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Is there a school bus from Kakkanad?"
          />
          <Button
            type="submit"
            icon={<Search className="size-4" />}
            loading={search.isPending}
            disabled={query.trim().length < 2}
          >
            Search
          </Button>
        </form>
        {search.error ? <ErrorBox error={search.error} /> : null}
        {search.data &&
          (search.data.length ? (
            <ol className="space-y-3">
              {search.data.map((p) => (
                <li key={p.chunk_id} className="rounded-control border border-rule px-3 py-2">
                  <div className="flex justify-between gap-2 text-xs text-muted">
                    <span>
                      {p.document}
                      {p.section && ` · ${p.section}`}
                    </span>
                    <span className="tabular-nums">score {p.score.toFixed(3)}</span>
                  </div>
                  <p className="mt-1 text-sm whitespace-pre-wrap text-ink-2">{p.content}</p>
                </li>
              ))}
            </ol>
          ) : (
            <p className="text-sm text-muted">Nothing matched. The agent would say a counsellor will confirm.</p>
          ))}
      </CardBody>
    </Card>
  );
}

export function KnowledgeDetail() {
  const { setId = "" } = useParams();
  const set = useKnowledgeSet(setId);
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const [approving, setApproving] = useState(false);

  const approve = useMutation({
    mutationFn: () => api.approveKnowledgeSet(setId),
    onSuccess: (updated) => {
      queryClient.setQueryData(keys.knowledgeSet(setId), updated);
      queryClient.invalidateQueries({ queryKey: keys.knowledgeSets });
      setApproving(false);
      toast("Knowledge set approved. Campaigns can use it now.");
    },
  });
  const revise = useMutation({
    mutationFn: () => api.reviseKnowledgeSet(setId),
    onSuccess: (draft) => {
      queryClient.invalidateQueries({ queryKey: keys.knowledgeSets });
      toast(`Version ${draft.version} started as a draft.`);
      void navigate(`/knowledge/${draft.id}`);
    },
    onError: (error) => toast(error.message, "error"),
  });

  if (set.isLoading) return <Spinner />;
  if (set.error || !set.data) return <ErrorBox error={set.error} />;
  const s = set.data;
  const editable = s.status === "draft";
  const factCount = s.fact_sheet?.facts.length ?? 0;

  return (
    <>
      <PageHeader
        documentTitle={`${s.name} v${s.version}`}
        eyebrow={
          <Link to="/knowledge" className="hover:text-ink-2">
            Knowledge
          </Link>
        }
        title={
          <span className="flex flex-wrap items-center gap-3">
            {s.name}
            <span className="text-base font-normal text-muted">v{s.version}</span>
            <StatusBadge status={s.status} />
          </span>
        }
        description={
          s.approved_at
            ? `Approved ${formatDateTime(s.approved_at)} by ${actorName(s.approved_by)}.`
            : "A draft: check the fact sheet, then approve it so campaigns can use it."
        }
        actions={
          editable ? (
            <Button
              variant="primary"
              icon={<CheckCircle2 className="size-4" />}
              disabled={!factCount}
              onClick={() => {
                approve.reset();
                setApproving(true);
              }}
            >
              Approve
            </Button>
          ) : s.status === "approved" ? (
            <Button onClick={() => revise.mutate()} loading={revise.isPending}>
              Start a new version
            </Button>
          ) : undefined
        }
      />
      {!editable && (
        <Notice tone="blue" className="mb-6">
          An {s.status} set cannot change, so calls always quote exactly what was approved. Start a new version to make
          changes.
        </Notice>
      )}
      <div className="space-y-6">
        <FactSheetEditor key={s.id} set={s} editable={editable} />
        <div className="grid gap-6 lg:grid-cols-2">
          <Documents set={s} editable={editable} />
          <SearchTester setId={s.id} />
        </div>
      </div>
      <ConfirmDialog
        open={approving}
        title="Approve this knowledge set?"
        confirmLabel="Approve"
        loading={approve.isPending}
        onConfirm={() => approve.mutate()}
        onCancel={() => setApproving(false)}
      >
        <p>
          The agent will quote these {factCount} facts to parents, and look up answers in the {s.documents.length}{" "}
          documents. The approval is recorded with your identity, and the set cannot be edited afterwards.
        </p>
        <p className="mt-2 text-muted">Only saved facts are approved: save any edits to the fact sheet first.</p>
        {approve.error ? <ErrorBox error={approve.error} className="mt-3" /> : null}
      </ConfirmDialog>
    </>
  );
}
