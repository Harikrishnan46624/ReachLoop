import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ClipboardCheck, ExternalLink } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";
import { api } from "../api/endpoints";
import { isForbidden, keys, LIST_LIMITS, useCampaigns, useEffectiveSpec, useReviewQueue } from "../api/queries";
import type { CampaignSpec, ReviewItem } from "../api/types";
import { ErrorBox, useToast } from "../components/feedback";
import { labelName, OutcomeView } from "../components/OutcomeView";
import { TranscriptPanel } from "../components/Transcript";
import {
  Button,
  Card,
  CardBody,
  CardHeader,
  EmptyState,
  Field,
  ListLimitNotice,
  Notice,
  PageHeader,
  Select,
  Spinner,
  Textarea,
} from "../components/ui";
import { cn } from "../lib/cn";
import { formatRelative, humanize } from "../lib/format";

function ReviewForm({ item, spec, onDone }: { item: ReviewItem; spec: CampaignSpec; onDone: () => void }) {
  const o = item.outcome;
  const labels = spec.outcome.labels;
  const initialLabel = labels.find((l) => l.key === o.label) ?? labels[0]!;
  const [label, setLabel] = useState(initialLabel.key);
  const [subLabel, setSubLabel] = useState(
    initialLabel.sub_labels.includes(o.sub_label) ? o.sub_label : (initialLabel.sub_labels[0] ?? "none"),
  );
  const [nextAction, setNextAction] = useState(
    spec.outcome.next_actions.includes(o.next_action) ? o.next_action : spec.outcome.next_actions[0]!,
  );
  const [summary, setSummary] = useState(o.summary);
  const originalFields = JSON.stringify(o.fields, null, 2);
  const [fields, setFields] = useState(originalFields);
  const [fieldsError, setFieldsError] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const queryClient = useQueryClient();
  const toast = useToast();
  const chosen = labels.find((l) => l.key === label)!;

  const submit = useMutation({
    mutationFn: (parsedFields: Record<string, unknown> | null) =>
      api.review(o.id, {
        outcome: label,
        sub_label: subLabel,
        next_action: nextAction,
        fields: parsedFields,
        summary: summary.trim() || null,
        note: note.trim() || null,
      }),
    onSuccess: (updated) => {
      queryClient.invalidateQueries({ queryKey: keys.reviewQueue });
      queryClient.invalidateQueries({ queryKey: keys.allTasks });
      queryClient.invalidateQueries({ queryKey: keys.call(o.call_attempt_id) });
      toast(updated.actioned_at ? "Reviewed. The follow-ups have started." : "Reviewed.");
      onDone();
    },
  });

  function save(event: FormEvent) {
    event.preventDefault();
    let parsed: Record<string, unknown> | null = null;
    if (fields !== originalFields) {
      try {
        parsed = JSON.parse(fields) as Record<string, unknown>;
      } catch {
        setFieldsError("The details are not valid JSON.");
        return;
      }
    }
    setFieldsError(null);
    submit.mutate(parsed);
  }

  const changed = label !== o.label || subLabel !== o.sub_label;

  return (
    <form onSubmit={save} className="space-y-4">
      <div className="grid gap-4 sm:grid-cols-3">
        <Field label="Outcome" htmlFor="review-label">
          <Select
            id="review-label"
            value={label}
            onChange={(e) => {
              const next = labels.find((l) => l.key === e.target.value)!;
              setLabel(next.key);
              setSubLabel(next.sub_labels[0] ?? "none");
            }}
          >
            {labels.map((l) => (
              <option key={l.key} value={l.key}>
                {l.label}
              </option>
            ))}
          </Select>
        </Field>
        <Field label="Detail" htmlFor="review-sub">
          <Select
            id="review-sub"
            value={subLabel}
            disabled={!chosen.sub_labels.length}
            onChange={(e) => setSubLabel(e.target.value)}
          >
            {chosen.sub_labels.length ? (
              chosen.sub_labels.map((s) => (
                <option key={s} value={s}>
                  {humanize(s)}
                </option>
              ))
            ) : (
              <option value="none">None</option>
            )}
          </Select>
        </Field>
        <Field label="Next action" htmlFor="review-next">
          <Select id="review-next" value={nextAction} onChange={(e) => setNextAction(e.target.value)}>
            {spec.outcome.next_actions.map((a) => (
              <option key={a} value={a}>
                {humanize(a)}
              </option>
            ))}
          </Select>
        </Field>
      </div>
      <p className="text-xs text-muted">{chosen.description}</p>
      <Field label="Summary" htmlFor="review-summary">
        <Textarea
          id="review-summary"
          rows={3}
          maxLength={Math.min(spec.outcome.summary_max_chars, 1000)}
          value={summary}
          onChange={(e) => setSummary(e.target.value)}
        />
      </Field>
      <details className="rounded-control border border-rule px-3 py-2">
        <summary className="cursor-pointer text-sm font-medium text-ink-2">Correct the details from the call</summary>
        <Textarea
          aria-label="Details as JSON"
          className="mt-2 min-h-40 font-mono text-xs"
          spellCheck={false}
          value={fields}
          onChange={(e) => setFields(e.target.value)}
        />
        <p className="mt-1 text-xs text-muted">
          Leave as is to keep the analyser’s details. They must fit the campaign’s outcome schema.
        </p>
        {fieldsError && <p className="mt-1 text-xs text-error">{fieldsError}</p>}
      </details>
      <Field
        label={changed ? "Why you changed the label" : "Note (optional)"}
        htmlFor="review-note"
        hint="Kept with the outcome and used to improve the analyser."
      >
        <Textarea id="review-note" rows={2} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
      </Field>
      {submit.error ? <ErrorBox error={submit.error} title="The review was not saved" /> : null}
      <div className="flex items-center justify-end gap-3">
        {!o.actioned_at && <span className="text-xs text-muted">Saving starts this outcome’s follow-ups.</span>}
        <Button type="submit" variant="primary" loading={submit.isPending}>
          {changed ? "Save correction" : "Confirm outcome"}
        </Button>
      </div>
    </form>
  );
}

function ReviewDetail({ item, onDone }: { item: ReviewItem; onDone: () => void }) {
  const { spec, campaign, isLoading, error } = useEffectiveSpec(item.campaign_id);
  if (isLoading) return <Spinner />;
  if (error || !spec)
    return <ErrorBox error={error ?? new Error("The campaign's outcome schema could not be loaded.")} />;
  return (
    <div className="space-y-6">
      <Card>
        <CardHeader
          title={campaign?.name ?? "Campaign"}
          description={`Attempt ${item.attempt_no} · analysed ${formatRelative(item.outcome.created_at)}`}
          actions={
            <>
              <Link
                to={`/people/${item.contact_id}`}
                className="inline-flex items-center gap-1 text-sm font-medium text-accent hover:text-accent-strong"
              >
                Whole journey
              </Link>
              <Link
                to={`/calls/${item.outcome.call_attempt_id}`}
                className="inline-flex items-center gap-1 text-sm font-medium text-accent hover:text-accent-strong"
              >
                Call details <ExternalLink className="size-3.5" aria-hidden />
              </Link>
            </>
          }
        />
        <CardBody>
          <OutcomeView outcome={item.outcome} spec={spec} />
        </CardBody>
      </Card>
      <Card>
        <CardHeader title="Transcript" />
        <CardBody>
          <TranscriptPanel callId={item.outcome.call_attempt_id} available />
        </CardBody>
      </Card>
      <Card>
        <CardHeader
          title="Your review"
          description="Reviewers are held to the outcome schema but not to the evidence rules: you may know what the transcript does not show."
        />
        <CardBody>
          <ReviewForm key={item.outcome.id} item={item} spec={spec} onDone={onDone} />
        </CardBody>
      </Card>
    </div>
  );
}

export function ReviewQueue() {
  const queue = useReviewQueue();
  const campaigns = useCampaigns();
  const [params, setParams] = useSearchParams();
  const items = queue.data ?? [];
  const selectedId = params.get("item");
  const selected = items.find((i) => i.outcome.id === selectedId) ?? items[0];
  const campaignName = (id: string) => campaigns.data?.find((c) => c.id === id)?.name ?? "Campaign";

  function select(id: string | null) {
    setParams(
      (current) => {
        if (id) current.set("item", id);
        else current.delete("item");
        return current;
      },
      { replace: true },
    );
  }

  function next() {
    const index = items.findIndex((i) => i.outcome.id === selected?.outcome.id);
    const following = items[index + 1] ?? items[index - 1];
    select(following?.outcome.id ?? null);
  }

  return (
    <>
      <PageHeader
        title="Review queue"
        description="Outcomes the analyser was not sure of, oldest first. Their WhatsApp messages and tasks wait until someone reviews them."
      />
      {queue.isLoading ? (
        <Spinner />
      ) : isForbidden(queue.error) ? (
        <Notice tone="amber" title="Not available for your role">
          Reviewing outcomes needs the reviewer, campaign manager, admin or owner role.
        </Notice>
      ) : queue.error ? (
        <ErrorBox error={queue.error} />
      ) : !items.length ? (
        <Card>
          <EmptyState icon={<ClipboardCheck className="size-8" />} title="Nothing to review">
            Every analysed call met its confidence threshold and evidence rules, so its follow-ups ran on their own.
          </EmptyState>
        </Card>
      ) : (
        <>
          <ListLimitNotice shown={items.length} limit={LIST_LIMITS.reviewQueue} what="outcomes, oldest first" />
          <div className="grid gap-6 lg:grid-cols-[20rem_1fr]">
            <Card className="self-start lg:sticky lg:top-6">
              <CardHeader
                title={items.length >= LIST_LIMITS.reviewQueue ? `${items.length}+ waiting` : `${items.length} waiting`}
              />
              <ul className="max-h-[70vh] divide-y divide-rule overflow-y-auto">
                {items.map((item) => (
                  <li key={item.outcome.id}>
                    <button
                      type="button"
                      onClick={() => select(item.outcome.id)}
                      className={cn(
                        "block w-full px-4 py-3 text-left text-sm hover:bg-paper-2",
                        item.outcome.id === selected?.outcome.id && "bg-accent-soft hover:bg-accent-soft",
                      )}
                    >
                      <div className="flex items-center justify-between gap-2">
                        <span className="font-medium text-ink">{labelName(undefined, item.outcome.label)}</span>
                        <span className="text-xs text-muted">{Math.round(item.outcome.confidence * 100)}%</span>
                      </div>
                      <div className="truncate text-xs text-muted">
                        {campaignName(item.campaign_id)} · {formatRelative(item.outcome.created_at)}
                      </div>
                      {item.outcome.summary && (
                        <p className="mt-1 line-clamp-2 text-xs text-ink-2">{item.outcome.summary}</p>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            </Card>
            {selected && <ReviewDetail key={selected.outcome.id} item={selected} onDone={next} />}
          </div>
        </>
      )}
    </>
  );
}
