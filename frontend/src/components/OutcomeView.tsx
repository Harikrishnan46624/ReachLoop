import type { CampaignSpec, Outcome } from "../api/types";
import { cn } from "../lib/cn";
import { actorName, formatDateTime, formatInr, humanize } from "../lib/format";
import { languageName } from "../lib/labels";
import { Badge, StatusBadge } from "./ui";

export function labelName(spec: CampaignSpec | undefined, key: string): string {
  if (key === "unanalysed") return "Not analysed";
  return spec?.outcome.labels.find((l) => l.key === key)?.label ?? humanize(key);
}

/** One list item or scalar as text; anything structured as JSON rather than "[object Object]". */
function scalar(v: unknown): string {
  return typeof v === "string" || typeof v === "number" || typeof v === "boolean" ? String(v) : JSON.stringify(v);
}

function value(v: unknown): string {
  if (v === null || v === undefined || v === "") return "None";
  if (typeof v === "boolean") return v ? "Yes" : "No";
  if (Array.isArray(v)) return v.length ? v.map((x) => humanize(scalar(x))).join(", ") : "None";
  if (typeof v === "string" && /^\d{4}-\d{2}-\d{2}T/.test(v)) return formatDateTime(v);
  return scalar(v);
}

function strings(v: unknown): string[] {
  return Array.isArray(v) ? v.map(String) : [];
}

/** The verdict that counts: the reviewer's where someone reviewed the call, otherwise the model's. */
function verdict(outcome: Outcome) {
  const review = outcome.validation_status === "reviewed" ? (outcome.review ?? {}) : {};
  const text = (key: string, fallback: string) => (typeof review[key] === "string" ? review[key] : fallback);
  const fields =
    review.fields && typeof review.fields === "object" ? (review.fields as Record<string, unknown>) : outcome.fields;
  return {
    label: outcome.review_label ?? text("outcome", outcome.label),
    subLabel: text("sub_label", outcome.sub_label),
    nextAction: text("next_action", outcome.next_action),
    summary: text("summary", outcome.summary),
    language: text("language", outcome.language ?? ""),
    fields,
  };
}

/** What the analyser (and any reviewer) concluded about a call. */
export function OutcomeView({ outcome, spec }: { outcome: Outcome; spec: CampaignSpec | undefined }) {
  const threshold = spec?.outcome.confidence_threshold;
  const low = threshold !== undefined && outcome.confidence < threshold;
  const analysis = outcome.analysis ?? {};
  const conflicts = strings(analysis.conflicts);
  const errors = strings(analysis.errors);
  const failure = typeof analysis.failure === "string" ? analysis.failure : null;
  const reviewed = outcome.validation_status === "reviewed";
  const v = verdict(outcome);
  const modelSaid = [labelName(spec, outcome.label), outcome.sub_label !== "none" && humanize(outcome.sub_label)]
    .filter(Boolean)
    .join(" · ");
  const changed = reviewed && (v.label !== outcome.label || v.subLabel !== outcome.sub_label);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-lg font-semibold text-ink">{labelName(spec, v.label)}</span>
        {v.subLabel !== "none" && <Badge>{humanize(v.subLabel)}</Badge>}
        <StatusBadge status={outcome.validation_status} />
        {changed && <span className="text-xs text-muted">the model said {modelSaid}</span>}
      </div>

      <dl className="grid grid-cols-2 gap-x-6 gap-y-3 text-sm sm:grid-cols-4">
        <div>
          <dt className="text-xs text-muted">{reviewed ? "Model confidence" : "Confidence"}</dt>
          <dd className={cn("font-medium", low && "text-warning")}>
            {Math.round(outcome.confidence * 100)}%
            {threshold !== undefined && (
              <span className="ml-1 text-xs font-normal text-muted">needs {Math.round(threshold * 100)}%</span>
            )}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-muted">Next action</dt>
          <dd className="font-medium">{humanize(v.nextAction)}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted">Language</dt>
          <dd>{languageName(v.language || null)}</dd>
        </div>
        <div>
          <dt className="text-xs text-muted">Follow-ups</dt>
          <dd>{outcome.actioned_at ? `Started ${formatDateTime(outcome.actioned_at)}` : "Waiting"}</dd>
        </div>
      </dl>

      {v.summary && (
        <div>
          <div className="text-xs text-muted">Summary</div>
          <p className="mt-0.5 max-w-[68ch] text-sm text-ink">{v.summary}</p>
        </div>
      )}

      {Object.keys(v.fields).length > 0 && (
        <div>
          <div className="mb-1 text-xs text-muted">Details from the call</div>
          <dl className="grid grid-cols-[minmax(8rem,auto)_1fr] gap-x-4 gap-y-1 rounded-control bg-paper-2 px-3 py-2 text-sm">
            {Object.entries(v.fields).map(([k, val]) => (
              <div key={k} className="contents">
                <dt className="text-muted">{humanize(k)}</dt>
                <dd className="text-ink">{value(val)}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}

      {(conflicts.length > 0 || errors.length > 0 || failure || low) && (
        <div className="rounded-control border border-warning/30 bg-warning-soft px-3 py-2 text-sm text-warning">
          <div className="font-medium">
            {reviewed ? "Why it was sent for review" : "Why a person needs to check this"}
          </div>
          <ul className="mt-1 list-disc space-y-0.5 pl-5">
            {failure && <li>The analysis failed: {humanize(failure)}</li>}
            {conflicts.map((c, i) => (
              <li key={`c${i}`}>{c}</li>
            ))}
            {errors.map((e, i) => (
              <li key={`e${i}`}>{e}</li>
            ))}
            {low && <li>The model’s confidence is below the campaign’s threshold.</li>}
          </ul>
        </div>
      )}

      {reviewed && outcome.review && (
        <div className="rounded-control border border-note/25 bg-note-soft px-3 py-2 text-sm text-note">
          Reviewed by <span title={outcome.reviewed_by ?? undefined}>{actorName(outcome.reviewed_by)}</span>{" "}
          {formatDateTime(outcome.reviewed_at)}
          {typeof outcome.review.note === "string" && outcome.review.note && (
            <p className="mt-1">“{outcome.review.note}”</p>
          )}
        </div>
      )}

      <p className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
        <span>{outcome.model_id}</span>
        <span>Prompt {outcome.prompt_version}</span>
        {typeof analysis.cost_inr === "string" && <span>{formatInr(analysis.cost_inr)}</span>}
        {typeof analysis.latency_ms === "number" && <span>{(analysis.latency_ms / 1000).toFixed(1)} s</span>}
      </p>
    </div>
  );
}
