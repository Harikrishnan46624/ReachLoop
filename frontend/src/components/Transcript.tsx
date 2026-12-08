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

function Turns({ transcript }: { transcript: TranscriptData }) {
  const duration = Math.round(
    (new Date(transcript.ended_at).getTime() - new Date(transcript.started_at).getTime()) / 1000,
  );
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-500">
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
                  agent ? "bg-brand-100 text-brand-800" : "bg-slate-200 text-slate-700",
                )}
                aria-label={agent ? "Agent" : "Caller"}
              >
                {agent ? <Bot className="size-4" /> : <User className="size-4" />}
              </span>
              <div
                className={cn(
                  "max-w-[80%] rounded-lg px-3 py-2 text-sm",
                  agent ? "bg-brand-50 text-slate-800" : "bg-slate-100 text-slate-800",
                )}
              >
                <p className="whitespace-pre-wrap">{turn.text}</p>
                <div className="mt-1 flex gap-2 text-[11px] text-slate-500">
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
          <div className="mb-2 flex items-center gap-1.5 text-sm font-medium text-slate-700">
            <Wrench className="size-4" aria-hidden /> Tools the agent used
          </div>
          <ul className="space-y-2">
            {transcript.tool_calls.map((call, i) => (
              <li key={i} className="rounded-md border border-slate-200 px-3 py-2 text-sm">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="font-mono text-xs">{call.name}</span>
                  <Badge tone={call.ok ? "green" : "red"}>{call.ok ? "Succeeded" : "Failed"}</Badge>
                  {call.at && <span className="text-xs text-slate-500">{formatTime(call.at)}</span>}
                </div>
                {Object.keys(call.arguments).length > 0 && (
                  <pre className="mt-1 overflow-x-auto text-xs text-slate-600">{JSON.stringify(call.arguments)}</pre>
                )}
                {call.result && (
                  <pre className="mt-1 overflow-x-auto text-xs text-slate-500">→ {JSON.stringify(call.result)}</pre>
                )}
                {call.error && <p className="mt-1 text-xs text-red-700">{call.error}</p>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/** The call's transcript. Reading one is written to the audit log, so it loads only on request. */
export function TranscriptPanel({ callId, available }: { callId: string; available: boolean }) {
  const [shown, setShown] = useState(false);
  const transcript = useQuery({
    queryKey: ["calls", callId, "transcript"],
    queryFn: () => api.transcript(callId),
    enabled: shown,
    staleTime: Infinity,
    gcTime: 60_000,
  });

  if (!available)
    return (
      <p className="text-sm text-slate-500">
        This call has no transcript: it was not answered, or the agent did not store one.
      </p>
    );
  if (!shown) {
    return (
      <div className="flex flex-wrap items-center gap-3">
        <Button icon={<Eye className="size-4" />} onClick={() => setShown(true)}>
          Show transcript
        </Button>
        <span className="text-xs text-slate-500">
          Transcripts hold what parents said. Each view is recorded in the audit log.
        </span>
      </div>
    );
  }
  if (transcript.isLoading) return <Spinner label="Loading transcript" />;
  if (transcript.error) {
    return isForbidden(transcript.error) ? (
      <Notice tone="amber">Your role cannot read transcripts.</Notice>
    ) : (
      <ErrorBox error={transcript.error} />
    );
  }
  return transcript.data ? <Turns transcript={transcript.data} /> : null;
}
