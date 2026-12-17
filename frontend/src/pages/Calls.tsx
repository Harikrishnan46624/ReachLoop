// Every call across campaigns, newest first. A row opens in place to show what the analysis found
// and the transcript; opening a transcript is recorded in the audit log. A call nobody answered
// can be retried: the person goes to the front of the campaign's queue for one more call.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, PhoneCall, PhoneIncoming, RotateCcw, Search } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { api } from "../api/endpoints";
import { isForbidden, keys, useCalls, useCampaigns } from "../api/queries";
import type { CallRow } from "../api/types";
import { ErrorBox, useToast } from "../components/feedback";
import { TranscriptLoader } from "../components/Transcript";
import {
  Badge,
  Button,
  Card,
  CardBody,
  Checkbox,
  EmptyState,
  Input,
  Notice,
  PageHeader,
  Select,
  Spinner,
  StatusBadge,
} from "../components/ui";
import { cn } from "../lib/cn";
import { formatCount, formatDateTime, formatDuration, formatRelative, humanize } from "../lib/format";
import { languageName, SYSTEM_OUTCOMES } from "../lib/labels";
import { PageButton } from "./people/People";

const PAGE = 50;
const COLUMNS = 7;

/** Retry for the latest unanswered call to a person; the dialler still runs every legal check. */
function RetryCall({ call }: { call: CallRow }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const who = call.contact_name ?? call.phone_masked;
  const retry = useMutation({
    mutationFn: () => api.retryCall(call.id),
    onSuccess: (queued) => {
      queryClient.invalidateQueries({ queryKey: ["calls", "list"] });
      queryClient.invalidateQueries({ queryKey: keys.contact(call.contact_id) });
      toast(
        queued.campaign_running
          ? `${who} is next to be called in ${call.campaign_name}. The call goes out within a minute, if it is inside calling hours.`
          : `${who} is queued. ${call.campaign_name} is not calling now, so the call goes out when it starts.`,
      );
    },
    onError: (error) => toast(error.message, "error"),
  });
  if (call.retry_queued)
    return (
      <span title="Waiting for the dialler. It calls within a minute while the campaign is running and inside its calling hours.">
        <Badge tone="blue">Retry queued</Badge>
      </span>
    );
  if (!call.can_retry) return null;
  return (
    <Button
      size="sm"
      icon={<RotateCcw className="size-3.5" aria-hidden />}
      loading={retry.isPending}
      onClick={() => retry.mutate()}
      aria-label={`Retry the call to ${who}`}
    >
      Retry
    </Button>
  );
}

function CallRows({ call, open, onToggle }: { call: CallRow; open: boolean; onToggle: () => void }) {
  const answered = call.system_outcome === "connected";
  const panelId = `call-panel-${call.id}`;
  return (
    <>
      <tr className={cn(open && "bg-paper-2")}>
        <td className="whitespace-nowrap">
          <button
            type="button"
            onClick={onToggle}
            aria-expanded={open}
            aria-controls={panelId}
            className="-mx-1 inline-flex items-center gap-1.5 rounded-control px-1 text-left hover:text-accent-strong"
          >
            <ChevronDown className={cn("size-4 text-muted", open && "rotate-180")} aria-hidden />
            <span>
              <span className="block text-ink">{formatRelative(call.started_at)}</span>
              <span className="block text-xs text-muted">{formatDateTime(call.started_at)}</span>
            </span>
          </button>
        </td>
        <td>
          <Link
            to={`/people/${call.contact_id}`}
            className={cn("font-medium hover:underline", call.contact_name ? "text-ink" : "text-muted italic")}
          >
            {call.contact_name ?? "No name"}
          </Link>
          <div className="font-mono text-xs text-muted">{call.phone_masked}</div>
        </td>
        <td className="max-w-48">
          <Link to={`/campaigns/${call.campaign_id}`} className="block truncate text-ink-2 hover:underline">
            {call.campaign_name}
          </Link>
          <div className="flex items-center gap-1 text-xs text-muted">
            {call.direction === "inbound" ? (
              <>
                <PhoneIncoming className="size-3" aria-hidden /> Called in
              </>
            ) : (
              `Attempt ${call.attempt_no}`
            )}
          </div>
        </td>
        <td>
          <div className="flex flex-wrap items-center gap-2">
            {call.system_outcome ? (
              <StatusBadge
                status={answered ? "done" : call.system_outcome === "no_answer" ? "pending" : "closed"}
                label={SYSTEM_OUTCOMES[call.system_outcome] ?? humanize(call.system_outcome)}
              />
            ) : (
              <Badge tone="blue">In progress</Badge>
            )}
            <RetryCall call={call} />
          </div>
        </td>
        <td>
          {call.outcome_label ? (
            <div className="flex flex-wrap items-center gap-1">
              <Badge tone="teal">{humanize(call.outcome_label)}</Badge>
              {call.outcome_status === "needs_review" && <Badge tone="amber">Review</Badge>}
            </div>
          ) : (
            <span className="text-muted">None</span>
          )}
        </td>
        <td className="num whitespace-nowrap">
          {call.duration_seconds ? formatDuration(call.duration_seconds) : "None"}
        </td>
        <td className="whitespace-nowrap text-xs text-muted">
          {call.has_transcript ? `${call.turn_count ?? 0} turns` : "None"}
        </td>
      </tr>
      {open && (
        <tr id={panelId}>
          <td colSpan={COLUMNS} className="bg-paper-2" aria-label="The call's outcome and transcript">
            <div className="grid gap-6 py-2 lg:grid-cols-[18rem_minmax(0,1fr)]">
              <div className="space-y-2 text-sm">
                <h3 className="text-xs font-medium text-muted">What the analysis found</h3>
                {call.outcome_label ? (
                  <>
                    <p className="font-medium text-ink">
                      {humanize(call.outcome_label)}
                      {call.outcome_sub_label && call.outcome_sub_label !== call.outcome_label
                        ? `, ${humanize(call.outcome_sub_label)}`
                        : ""}
                    </p>
                    {call.outcome_summary && <p className="text-ink-2">{call.outcome_summary}</p>}
                  </>
                ) : (
                  <p className="text-muted">{answered ? "Not analysed yet." : "Only answered calls are analysed."}</p>
                )}
                <div className="flex flex-wrap gap-x-3 gap-y-1 pt-1 text-xs">
                  <Link to={`/calls/${call.id}`} className="font-medium text-accent-strong hover:underline">
                    Call details
                  </Link>
                  <Link to={`/people/${call.contact_id}`} className="font-medium text-accent-strong hover:underline">
                    Whole journey
                  </Link>
                </div>
              </div>
              <div className="min-w-0">
                <h3 className="mb-2 text-xs font-medium text-muted">
                  Transcript{call.opening_language ? `, opened in ${languageName(call.opening_language)}` : ""}
                </h3>
                {call.has_transcript ? (
                  <TranscriptLoader callId={call.id} />
                ) : (
                  <p className="text-sm text-muted">
                    This call has no transcript: it was not answered, or none was stored.
                  </p>
                )}
              </div>
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

export function Calls() {
  const [params, setParams] = useSearchParams();
  const campaigns = useCampaigns();
  const campaignId = params.get("campaign") ?? undefined;
  const result = params.get("result") ?? undefined;
  const withTranscript = params.get("transcripts") === "1";
  const q = params.get("q") ?? "";
  const offset = Math.max(0, Number(params.get("from") ?? 0) || 0);
  const [typed, setTyped] = useState(q);
  const [open, setOpen] = useState<Set<string>>(new Set());

  const set = (changes: Record<string, string | undefined>) =>
    setParams(
      (current) => {
        for (const [key, value] of Object.entries(changes)) {
          if (value) current.set(key, value);
          else current.delete(key);
        }
        return current;
      },
      { replace: true },
    );
  const setLatest = useRef(set);
  useEffect(() => {
    setLatest.current = set;
  });
  useEffect(() => {
    const value = typed.trim();
    if (value === q) return;
    const timer = setTimeout(() => setLatest.current({ q: value || undefined, from: undefined }), 300);
    return () => clearTimeout(timer);
  }, [typed, q]);

  const calls = useCalls({
    campaign_id: campaignId,
    result,
    with_transcript: withTranscript || undefined,
    q: q || undefined,
    limit: PAGE,
    offset,
  });
  const data = calls.data;
  const toggle = (id: string) =>
    setOpen((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <>
      <PageHeader
        title="Calls"
        description="Every call the agent made or answered, newest first. Open a row to read what was said and what the analysis found."
      />
      {isForbidden(calls.error) ? (
        <Notice tone="amber" title="Not available for your role">
          Calls name the people called, so they need the counsellor, reviewer, campaign manager, admin or owner role.
        </Notice>
      ) : (
        <>
          {data?.items.some((c) => c.retry_queued) && (
            <Notice tone="blue" title="A retry is waiting to be called" className="mb-4">
              The dialler places it within a minute, but only while the campaign is running and inside its calling
              hours. Outside those hours, or while the campaign is paused, it waits and goes out at the next opening.
              Consent and do-not-disturb checks still run before the call. If the call does not go out, check the
              campaign is running and use Retry again.
            </Notice>
          )}
          <Card>
            <div className="flex flex-wrap items-end gap-3 border-b border-rule px-5 py-4">
              <div className="relative w-full sm:w-64">
                <Search
                  className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted"
                  aria-hidden
                />
                <Input
                  type="search"
                  value={typed}
                  onChange={(e) => setTyped(e.target.value)}
                  placeholder="Name or last 4 digits"
                  aria-label="Search calls by person"
                  className="pl-9"
                />
              </div>
              <Select
                aria-label="Campaign"
                className="w-full sm:w-56"
                value={campaignId ?? ""}
                onChange={(e) => set({ campaign: e.target.value || undefined, from: undefined })}
              >
                <option value="">All campaigns</option>
                {campaigns.data?.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </Select>
              <Select
                aria-label="Result"
                className="w-full sm:w-44"
                value={result ?? ""}
                onChange={(e) => set({ result: e.target.value || undefined, from: undefined })}
              >
                <option value="">Any result</option>
                {Object.entries(SYSTEM_OUTCOMES).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </Select>
              <Checkbox
                className="self-center"
                label="Only with a transcript"
                checked={withTranscript}
                onChange={(e) => set({ transcripts: e.target.checked ? "1" : undefined, from: undefined })}
              />
              {data && (
                <span className="ml-auto self-center text-xs text-muted tabular-nums">
                  {formatCount(data.total)} {data.total === 1 ? "call" : "calls"}
                </span>
              )}
            </div>
            {calls.isLoading ? (
              <Spinner label="Loading calls" />
            ) : calls.error ? (
              <CardBody>
                <ErrorBox error={calls.error} />
              </CardBody>
            ) : data && data.items.length ? (
              <div className={cn("overflow-x-auto", calls.isPlaceholderData && "opacity-60")}>
                <table className="table">
                  <thead>
                    <tr>
                      <th>When</th>
                      <th>Person</th>
                      <th>Campaign</th>
                      <th>Result</th>
                      <th>Outcome</th>
                      <th className="text-right">Length</th>
                      <th>Transcript</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.items.map((call) => (
                      <CallRows key={call.id} call={call} open={open.has(call.id)} onToggle={() => toggle(call.id)} />
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState
                icon={<PhoneCall />}
                title={q || result || withTranscript || campaignId ? "No calls match" : "No calls yet"}
              >
                {q || result || withTranscript || campaignId
                  ? "Clear a filter to see more."
                  : "Calls appear here once a campaign runs, or someone calls your inbound line."}
              </EmptyState>
            )}
            {data && data.total > PAGE && (
              <div className="flex items-center justify-between border-t border-rule px-5 py-2 text-xs text-muted">
                <span className="tabular-nums">
                  {formatCount(offset + 1)} to {formatCount(Math.min(offset + PAGE, data.total))} of{" "}
                  {formatCount(data.total)}
                </span>
                <span className="flex gap-1">
                  <PageButton
                    label="Previous page"
                    disabled={offset === 0}
                    onClick={() => set({ from: offset - PAGE > 0 ? String(offset - PAGE) : undefined })}
                  >
                    <ChevronDown className="size-4 rotate-90" aria-hidden />
                  </PageButton>
                  <PageButton
                    label="Next page"
                    disabled={offset + PAGE >= data.total}
                    onClick={() => set({ from: String(offset + PAGE) })}
                  >
                    <ChevronDown className="size-4 -rotate-90" aria-hidden />
                  </PageButton>
                </span>
              </div>
            )}
          </Card>
        </>
      )}
    </>
  );
}
