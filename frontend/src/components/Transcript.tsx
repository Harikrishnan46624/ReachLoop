import { useQuery } from "@tanstack/react-query";
import { Bot, Eye, User, Wrench } from "lucide-react";
import { useState } from "react";
import { api } from "../api/endpoints";
import { isForbidden } from "../api/queries";
import type { Transcript as TranscriptData } from "../api/types";
import { cn } from "../lib/cn";
import { formatDateTime, formatDuration, formatTime, humanize } from "../lib/format";
import { languageName } from "../lib/labels";
import { ErrorBox } from "./feedback";
import { Badge, Button, Notice, Spinner } from "./ui";

/** What was said on a call, turn by turn, and the tools the agent used. */
export function TranscriptTurns({ transcript }: { transcript: TranscriptData }) {
  const duration = Math.round(
    (new Date(transcript.ended_at).getTime() - new Date(transcript.started_at).getTime()) / 1000,
  );
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
        <span>Started {formatDateTime(transcript.started_at)}</span>
        <span>{formatDuration(duration)}</span>
        <span>Opened in {languageName(transcript.opening_language)}</span>
        {transcript.end_reason && <span>Ended: {humanize(transcript.end_reason)}</span>}
      </div>
      <ol className="space-y-3">
        {transcript.turns.map((turn, i) => {
          const agent = turn.speaker === "agent";
          return (
            <li key={i} className={cn("flex gap-2", agent ? "" : "flex-row-reverse")}>
              <span
                className={cn(
                  "mt-1 flex size-7 shrink-0 items-center justify-center rounded-full",
                  agent ? "bg-accent-soft text-accent-strong" : "bg-paper-3 text-ink-2",
                )}
                aria-label={agent ? "Agent" : "Caller"}
              >
                {agent ? <Bot className="size-4" /> : <User className="size-4" />}
              </span>
              <div
                className={cn(
                  "max-w-[80%] rounded-card px-3 py-2 text-sm",
                  agent ? "bg-accent-soft text-ink" : "bg-paper-3 text-ink",
                )}
              >
                <p className="whitespace-pre-wrap">{turn.text}</p>
                <div className="mt-1 flex gap-2 text-[11px] text-muted">
                  {turn.started_at && <span>{formatTime(turn.started_at)}</span>}
                  {turn.language && turn.language !== transcript.opening_language && (
                    <span>{languageName(turn.language)}</span>
                  )}
                  {turn.interrupted && <span>interrupted</span>}
                </div>
              </div>
            </li>
          );
        })}
      </ol>
      {transcript.tool_calls.length > 0 && (
        <div>
          <div className="mb-2 flex items-center gap-1.5 text-sm font-medium text-ink-2">
            <Wrench className="size-4" aria-hidden /> Tools the agent used
          </div>
          <ul className="space-y-2">
            {transcript.tool_calls.map((call, i) => (
              <li key={i} className="rounded-control border border-rule px-3 py-2 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-xs">{call.name}</span>
                  <Badge tone={call.ok ? "green" : "red"}>{call.ok ? "Succeeded" : "Failed"}</Badge>
                  {call.at && <span className="text-xs text-muted">{formatTime(call.at)}</span>}
                </div>
                {Object.keys(call.arguments).length > 0 && (
                  <pre className="mt-1 overflow-x-auto text-xs text-ink-2">{JSON.stringify(call.arguments)}</pre>
                )}
                {call.result && (
                  <pre className="mt-1 overflow-x-auto text-xs text-muted">→ {JSON.stringify(call.result)}</pre>
                )}
                {call.error && <p className="mt-1 text-xs text-error">{call.error}</p>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

function useTranscript(callId: string, enabled: boolean) {
  return useQuery({
    queryKey: ["calls", callId, "transcript"],
    queryFn: () => api.transcript(callId),
    enabled,
    staleTime: Infinity,
    gcTime: 60_000,
  });
}

/** A transcript that loads as soon as it is shown: the caller has already asked for it. */
export function TranscriptLoader({ callId }: { callId: string }) {
  const transcript = useTranscript(callId, true);
  if (transcript.isLoading) return <Spinner label="Loading transcript" />;
  if (transcript.error) {
    return isForbidden(transcript.error) ? (
      <Notice tone="amber">Your role cannot read transcripts.</Notice>
    ) : (
      <ErrorBox error={transcript.error} />
    );
  }
  return transcript.data ? <TranscriptTurns transcript={transcript.data} /> : null;
}

/** The call's transcript. Reading one is written to the audit log, so it loads only on request. */
export function TranscriptPanel({ callId, available }: { callId: string; available: boolean }) {
  const [shown, setShown] = useState(false);

  if (!available)
    return (
      <p className="text-sm text-muted">
        This call has no transcript: it was not answered, or the agent did not store one.
      </p>
    );
  if (!shown) {
    return (
      <div className="flex flex-wrap items-center gap-3">
        <Button icon={<Eye className="size-4" />} onClick={() => setShown(true)}>
          Show transcript
        </Button>
        <span className="text-xs text-muted">
          Transcripts hold what parents said. Each view is recorded in the audit log.
        </span>
      </div>
    );
  }
  return <TranscriptLoader callId={callId} />;
}
