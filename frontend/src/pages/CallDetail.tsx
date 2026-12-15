import { Link, useParams } from "react-router";
import { useCall, useEffectiveSpec } from "../api/queries";
import { ErrorBox } from "../components/feedback";
import { OutcomeView } from "../components/OutcomeView";
import { TranscriptPanel } from "../components/Transcript";
import { Card, CardBody, CardHeader, LinkButton, PageHeader, Spinner, StatusBadge } from "../components/ui";
import { formatDateTime, formatDuration, humanize, shortId } from "../lib/format";
import { SYSTEM_OUTCOMES } from "../lib/labels";

export function CallDetail() {
  const { callId = "" } = useParams();
  const call = useCall(callId);
  const { spec, campaign } = useEffectiveSpec(call.data?.campaign_id);

  if (call.isLoading) return <Spinner />;
  if (call.error || !call.data) return <ErrorBox error={call.error} />;
  const c = call.data;

  return (
    <>
      <PageHeader
        eyebrow={
          campaign ? (
            <Link to={`/campaigns/${campaign.id}`} className="hover:text-ink-2">
              {campaign.name}
            </Link>
          ) : (
            "Call"
          )
        }
        title={`Call attempt ${c.attempt_no}`}
        description={`Attempt ${shortId(c.id)} · contact ${shortId(c.contact_id)}`}
        actions={
          <>
            <LinkButton to={`/people/${c.contact_id}`}>Whole journey</LinkButton>
            {c.outcome?.validation_status === "needs_review" && (
              <LinkButton to={`/review?item=${c.outcome.id}`} variant="primary">
                Review this outcome
              </LinkButton>
            )}
          </>
        }
      />
      <div className="grid gap-6 lg:grid-cols-[18rem_1fr]">
        <Card className="self-start">
          <CardHeader title="The call" />
          <CardBody>
            <dl className="space-y-3 text-sm">
              <div>
                <dt className="text-xs text-muted">Result</dt>
                <dd>
                  {c.system_outcome ? (
                    <StatusBadge status={c.system_outcome} label={SYSTEM_OUTCOMES[c.system_outcome]} />
                  ) : (
                    "In progress"
                  )}
                </dd>
              </div>
              <div>
                <dt className="text-xs text-muted">Time band</dt>
                <dd>{humanize(c.band)}</dd>
              </div>
              <div>
                <dt className="text-xs text-muted">Started</dt>
                <dd>{formatDateTime(c.started_at)}</dd>
              </div>
              <div>
                <dt className="text-xs text-muted">Answered</dt>
                <dd>{formatDateTime(c.answered_at)}</dd>
              </div>
              <div>
                <dt className="text-xs text-muted">Length</dt>
                <dd>{formatDuration(c.duration_seconds)}</dd>
              </div>
              <div>
                <dt className="text-xs text-muted">Answering machine check</dt>
                <dd>{humanize(c.amd_result)}</dd>
              </div>
              {c.sip_status !== null && (
                <div>
                  <dt className="text-xs text-muted">SIP status</dt>
                  <dd className="font-mono">{c.sip_status}</dd>
                </div>
              )}
            </dl>
          </CardBody>
        </Card>
        <div className="space-y-6">
          <Card>
            <CardHeader title="Outcome" />
            <CardBody>
              {c.outcome ? (
                <OutcomeView outcome={c.outcome} spec={spec} />
              ) : (
                <p className="text-sm text-muted">
                  {c.system_outcome === "connected"
                    ? "The call is being analysed."
                    : "Only connected calls are analysed."}
                </p>
              )}
            </CardBody>
          </Card>
          <Card>
            <CardHeader title="Transcript" />
            <CardBody>
              <TranscriptPanel callId={c.id} available={c.has_transcript} />
            </CardBody>
          </Card>
        </div>
      </div>
    </>
  );
}
