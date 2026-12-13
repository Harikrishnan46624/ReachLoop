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
  if (v === null || v === undefined || v === "") return "—";
  if (typeof v === "boolean") return v ? "Yes" : "No";
  if (Array.isArray(v)) return v.length ? v.map((x) => humanize(scalar(x))).join(", ") : "—";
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
        <span className="text-lg font-semibold text-slate-900">{labelName(spec, v.label)}</span>
        {v.subLabel !== "none" && <Badge>{humanize(v.subLabel)}</Badge>}
        <StatusBadge status={outcome.validation_status} />
        {changed && <span className="text-xs text-slate-500">the model said {modelSaid}</span>}
      </div>

      <dl className="grid grid-cols-2 gap-x-6 gap-y-3 text-sm sm:grid-cols-4">
        <div>
          <dt className="text-xs text-slate-500">{reviewed ? "Model confidence" : "Confidence"}</dt>
          <dd className={cn("font-medium", low && "text-amber-700")}>
            {Math.round(outcome.confidence * 100)}%
            {threshold !== undefined && (
              <span className="ml-1 text-xs font-normal text-slate-500">needs {Math.round(threshold * 100)}%</span>
            )}
          </dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500">Next action</dt>
          <dd className="font-medium">{humanize(v.nextAction)}</dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500">Language</dt>
          <dd>{languageName(v.language || null)}</dd>
        </div>
        <div>
          <dt className="text-xs text-slate-500">Follow-ups</dt>
          <dd>{outcome.actioned_at ? `Started ${formatDateTime(outcome.actioned_at)}` : "Waiting"}</dd>
        </div>
      </dl>

      {v.summary && (
        <div>
          <div className="text-xs text-slate-500">Summary</div>
          <p className="mt-0.5 text-sm text-slate-800">{v.summary}</p>
        </div>
      )}

      {Object.keys(v.fields).length > 0 && (
        <div>
          <div className="mb-1 text-xs text-slate-500">Details from the call</div>
          <dl className="grid grid-cols-[minmax(8rem,auto)_1fr] gap-x-4 gap-y-1 rounded-md bg-slate-50 px-3 py-2 text-sm">
            {Object.entries(v.fields).map(([k, val]) => (
              <div key={k} className="contents">
                <dt className="text-slate-500">{humanize(k)}</dt>
                <dd className="text-slate-800">{value(val)}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}

      {(conflicts.length > 0 || errors.length > 0 || failure || low) && (
        <div className="rounded-md border border-amber-200 bg-amber-50 px-3 py-2 text-sm text-amber-900">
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
            {low && <li>The model's confidence is below the campaign's threshold.</li>}
          </ul>
        </div>
      )}

      {reviewed && outcome.review && (
        <div className="rounded-md border border-violet-200 bg-violet-50 px-3 py-2 text-sm text-violet-900">
          Reviewed by <span title={outcome.reviewed_by ?? undefined}>{actorName(outcome.reviewed_by)}</span>{" "}
          {formatDateTime(outcome.reviewed_at)}
          {typeof outcome.review.note === "string" && outcome.review.note && (
            <p className="mt-1">“{outcome.review.note}”</p>
          )}
        </div>
      )}

      <p className="text-xs text-slate-400">
        {outcome.model_id} · prompt {outcome.prompt_version}
        {typeof analysis.cost_inr === "string" && ` · ${formatInr(analysis.cost_inr)}`}
        {typeof analysis.latency_ms === "number" && ` · ${(analysis.latency_ms / 1000).toFixed(1)} s`}
      </p>
    </div>
  );
}
