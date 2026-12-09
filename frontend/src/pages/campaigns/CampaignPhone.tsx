import { useMutation, useQueryClient } from "@tanstack/react-query";
import { PhoneCall, PhoneIncoming, PhoneOff, RefreshCw } from "lucide-react";
import { useState } from "react";
import { Link } from "react-router";
import { api } from "../../api/endpoints";
import { keys, useInboundLine, useTestCallSetup } from "../../api/queries";
import type { CampaignDetail, InboundLine, TestCallOut } from "../../api/types";
import { ErrorBox, useToast } from "../../components/feedback";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  ConfirmDialog,
  Field,
  Input,
  LinkButton,
  Notice,
  Select,
  Spinner,
} from "../../components/ui";
import { formatDateTime } from "../../lib/format";

/** Development only: ring one of the team's phones with this campaign's agent, as the draft is now.
 * The call runs on an archived "[test]" copy, so the campaign's own results stay untouched. */
function TestCallCard({ campaign }: { campaign: CampaignDetail }) {
  const setup = useTestCallSetup();
  const toast = useToast();
  const [phone, setPhone] = useState(0);
  const [name, setName] = useState("");
  const [placed, setPlaced] = useState<TestCallOut | null>(null);

  const ring = useMutation({
    mutationFn: () => api.placeTestCall(campaign.id, phone, name.trim() || undefined),
    onSuccess: (call) => {
      setPlaced(call);
      toast(`Ringing ${call.to_masked}.`);
    },
  });

  return (
    <Card>
      <CardHeader
        title="Test call"
        description="Hear the agent on your own phone before anyone else does. It uses the current draft, so you can test before publishing."
      />
      <CardBody className="space-y-4">
        {setup.isLoading ? (
          <Spinner />
        ) : setup.error ? (
          <ErrorBox error={setup.error} />
        ) : !setup.data?.available ? (
          <Notice tone="amber" title="Test calls are not available">
            {setup.data?.reason}
          </Notice>
        ) : (
          <>
            <div className="grid gap-4 sm:grid-cols-2">
              <Field label="Ring" htmlFor="test-phone" hint="Team phones set up on the server.">
                <Select id="test-phone" value={phone} onChange={(e) => setPhone(Number(e.target.value))}>
                  {setup.data.phones.map((p) => (
                    <option key={p.index} value={p.index}>
                      {p.masked}
                    </option>
                  ))}
                </Select>
              </Field>
              <Field label="Your name (optional)" htmlFor="test-name" hint="The agent greets you by it.">
                <Input
                  id="test-name"
                  value={name}
                  maxLength={100}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Priya"
                />
              </Field>
            </div>
            <div className="flex flex-wrap items-center gap-3">
              <Button
                variant="primary"
                icon={<PhoneCall className="size-4" />}
                loading={ring.isPending}
                onClick={() => {
                  ring.reset();
                  ring.mutate();
                }}
              >
                Ring my phone
              </Button>
              <span className="text-sm text-slate-500">Calls from {setup.data.from_number}.</span>
            </div>
            <ErrorBox error={ring.error} title="The test call was not placed" />
            {placed && !ring.error && (
              <Notice tone="green" title={`Ringing ${placed.to_masked}`}>
                When the call ends, its transcript and outcome appear on{" "}
                <Link className="font-medium underline" to={`/calls/${placed.attempt_id}`}>
                  the call's page
                </Link>
                .
              </Notice>
            )}
          </>
        )}
      </CardBody>
    </Card>
  );
}

function LineState({ line, campaign }: { line: InboundLine; campaign: CampaignDetail }) {
  if (!line.enabled) return <Badge>Not answering</Badge>;
  if (line.source_campaign_id === campaign.id) {
    return <Badge tone="green">Answering with this campaign{line.version ? ` · snapshot v${line.version}` : ""}</Badge>;
  }
  return <Badge tone="blue">Answered by “{line.source_campaign_name}”</Badge>;
}

/** People call the platform's number and this campaign's agent answers. Calls are recorded on an
 * archived "[inbound]" copy, made from the draft when the line is switched on. */
function IncomingCallsCard({ campaign }: { campaign: CampaignDetail }) {
  const line = useInboundLine();
  const queryClient = useQueryClient();
  const toast = useToast();
  const [confirm, setConfirm] = useState<"on" | "off" | null>(null);

  const done = (message: string) => (data: InboundLine) => {
    queryClient.setQueryData(keys.inboundLine, data);
    queryClient.invalidateQueries({ queryKey: keys.campaigns });
    toast(message);
    setConfirm(null);
  };
  const answer = useMutation({
    mutationFn: () => api.answerInbound(campaign.id),
    onSuccess: done("Incoming calls are answered with this campaign."),
  });
  const stop = useMutation({ mutationFn: api.switchOffInbound, onSuccess: done("Incoming calls are switched off.") });

  if (line.isLoading) return <Spinner />;
  if (line.error || !line.data) return <ErrorBox error={line.error} />;
  const l = line.data;
  const mine = l.enabled && l.source_campaign_id === campaign.id;
  const open = (which: "on" | "off") => {
    answer.reset();
    stop.reset();
    setConfirm(which);
  };

  return (
    <Card>
      <CardHeader
        title="Incoming calls"
        description="Anyone who calls ReachLoop's number reaches this campaign's agent, with its persona, knowledge and visit booking."
        actions={<LineState line={l} campaign={campaign} />}
      />
      <CardBody className="space-y-4">
        {!l.number_e164 ? (
          <Notice tone="amber" title="No phone number yet">
            ReachLoop has no phone number for people to call yet.
          </Notice>
        ) : l.held_elsewhere ? (
          <Notice tone="amber" title="This number is in use">
            Another workspace answers calls to {l.number_e164}.
          </Notice>
        ) : (
          <>
            <p className="text-sm text-slate-700">
              People call <strong className="font-mono">{l.number_e164}</strong>. The agent answers, says it is a
              virtual assistant and that the call is recorded, then helps the caller.
            </p>
            {!l.calling_configured && (
              <Notice tone="amber" title="Calling is not configured on the server">
                You can switch the line on now; calls are answered once the Sarvam settings are in place.
              </Notice>
            )}
            {mine && (
              <p className="text-sm text-slate-500">
                Switched on {formatDateTime(l.updated_at)}. The agent uses the draft as it was then: after you change
                the campaign, update the snapshot.
              </p>
            )}
            <div className="flex flex-wrap gap-3">
              {mine ? (
                <>
                  <Button icon={<RefreshCw className="size-4" />} onClick={() => open("on")}>
                    Update to the current draft
                  </Button>
                  <Button variant="ghost" icon={<PhoneOff className="size-4" />} onClick={() => open("off")}>
                    Stop answering
                  </Button>
                  {l.answer_campaign_id && (
                    <LinkButton to={`/campaigns/${l.answer_campaign_id}`} variant="ghost">
                      See incoming calls
                    </LinkButton>
                  )}
                </>
              ) : (
                <Button variant="primary" icon={<PhoneIncoming className="size-4" />} onClick={() => open("on")}>
                  {l.enabled ? "Answer with this campaign instead" : "Answer calls with this campaign"}
                </Button>
              )}
            </div>
            {/* An error from the last attempt stays visible after the dialog closes. */}
            {confirm === null && <ErrorBox error={answer.error ?? stop.error} title="The line did not change" />}
          </>
        )}
      </CardBody>

      <ConfirmDialog
        open={confirm === "on"}
        title={mine ? "Update the agent?" : "Answer incoming calls?"}
        confirmLabel={mine ? "Update" : "Answer calls"}
        loading={answer.isPending}
        onConfirm={() => answer.mutate()}
        onCancel={() => setConfirm(null)}
      >
        <p>
          Calls to <strong>{l.number_e164}</strong> will be answered with <strong>{campaign.name}</strong> as its draft
          is now. Each answered call is charged to your prepaid credit, per connected minute.
        </p>
        {l.enabled && !mine && (
          <p className="mt-2">“{l.source_campaign_name}” stops answering. Its recorded calls are kept.</p>
        )}
        <p className="mt-2 text-slate-500">
          The draft must pass every publish check except the calling number's. Callers are never called back
          automatically; the campaign's playbook still sends its WhatsApp follow-ups and counsellor tasks.
        </p>
        <ErrorBox error={answer.error} className="mt-3" />
      </ConfirmDialog>

      <ConfirmDialog
        open={confirm === "off"}
        title="Stop answering?"
        confirmLabel="Stop answering"
        danger
        loading={stop.isPending}
        onConfirm={() => stop.mutate()}
        onCancel={() => setConfirm(null)}
      >
        <p>New callers hear that the line cannot take calls right now. Calls in progress finish and are recorded.</p>
        <ErrorBox error={stop.error} className="mt-3" />
      </ConfirmDialog>
    </Card>
  );
}

export function CampaignPhone({ campaign }: { campaign: CampaignDetail }) {
  return (
    <div className="grid gap-6 xl:grid-cols-2">
      <IncomingCallsCard campaign={campaign} />
      <TestCallCard campaign={campaign} />
    </div>
  );
}
