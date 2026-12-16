// Beside a person's journey: how warm the lead is and why, whose family it is, and the admission
// stages the office has recorded. Stages are never deleted: a mistake is withdrawn and stays listed.

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import {
  growthApi,
  LOST_REASONS,
  STAGE_LABELS,
  useAdmissions,
  useCounsellors,
  type LostReason,
} from "../../api/growth";
import { isForbidden, keys } from "../../api/queries";
import type { AdmissionStage, ContactJourney } from "../../api/types";
import { ErrorBox, useToast } from "../../components/feedback";
import { AdmissionBadge, LeadBadge } from "../../components/growth";
import { Button, Card, CardBody, CardHeader, Field, Input, Select } from "../../components/ui";
import { actorName, formatDate, formatRelative, istToday } from "../../lib/format";

export function LeadPanel({ journey }: { journey: ContactJourney }) {
  const contact = journey.contact;
  const counsellors = useCounsellors();
  const queryClient = useQueryClient();
  const toast = useToast();
  const assign = useMutation({
    mutationFn: (counsellorId: string | null) => growthApi.assign(contact.id, counsellorId),
    onSuccess: (_, counsellorId) => {
      const name = counsellors.data?.find((c) => c.id === counsellorId)?.name;
      toast(name ? `${name} now has this family and their open tasks.` : "The family has no counsellor now.");
    },
    onError: (error) => toast(error.message, "error"),
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: keys.contact(contact.id) });
      queryClient.invalidateQueries({ queryKey: ["contacts", "list"] });
      queryClient.invalidateQueries({ queryKey: keys.allTasks });
    },
  });
  const active = counsellors.data?.filter((c) => c.active || c.id === contact.counsellor_id) ?? [];

  return (
    <Card>
      <CardHeader title="Lead" />
      <CardBody className="space-y-4 text-sm">
        {contact.lead_score !== null ? (
          <div>
            <div className="flex items-center gap-2">
              <LeadBadge tier={contact.lead_tier} score={contact.lead_score} />
              <span className="text-xs text-muted">updated {formatRelative(contact.lead_scored_at)}</span>
            </div>
            <ul className="mt-2 space-y-1 text-xs text-ink-2">
              {contact.lead_score_reasons.slice(0, 5).map((r) => (
                <li key={r.reason} className="flex justify-between gap-2">
                  <span>{r.reason}</span>
                  <span className="text-muted tabular-nums">
                    {r.points > 0 ? `+${r.points}` : r.points === 0 ? "" : r.points}
                  </span>
                </li>
              ))}
            </ul>
          </div>
        ) : (
          <p className="text-muted">Scored after the first call, visit or reply.</p>
        )}
        <Field label="Counsellor" htmlFor="lead-counsellor" hint="Their tasks for this family follow the choice.">
          {isForbidden(counsellors.error) ? (
            <p className="text-muted">{contact.counsellor_name ?? "Nobody yet"}</p>
          ) : (
            <Select
              id="lead-counsellor"
              value={contact.counsellor_id ?? ""}
              disabled={assign.isPending}
              onChange={(e) => assign.mutate(e.target.value || null)}
            >
              <option value="">Nobody yet</option>
              {active.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                  {c.active ? "" : " (inactive)"}
                </option>
              ))}
            </Select>
          )}
        </Field>
      </CardBody>
    </Card>
  );
}

export function AdmissionPanel({ journey }: { journey: ContactJourney }) {
  const contactId = journey.contact.id;
  const records = useAdmissions(contactId);
  const queryClient = useQueryClient();
  const toast = useToast();
  const [stage, setStage] = useState<AdmissionStage>(nextStage(journey.contact.admission_stage));
  const [date, setDate] = useState(istToday());
  const [reason, setReason] = useState<LostReason>("fees");
  const [ref, setRef] = useState("");

  const refresh = () => {
    queryClient.invalidateQueries({ queryKey: ["contacts"] });
  };
  const record = useMutation({
    mutationFn: () =>
      growthApi.recordAdmission(contactId, {
        stage,
        occurred_on: date,
        lost_reason: stage === "lost" ? reason : null,
        external_ref: ref.trim() || null,
      }),
    onSuccess: ({ created }) => {
      toast(created ? `${STAGE_LABELS[stage]} recorded.` : "That stage was already recorded for that day.");
      setRef("");
    },
    onSettled: refresh,
  });
  const withdraw = useMutation({
    mutationFn: (recordId: string) => growthApi.voidAdmission(recordId),
    onSuccess: () => toast("Stage withdrawn. It stays in the history, marked withdrawn."),
    onError: (error) => toast(error.message, "error"),
    onSettled: refresh,
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    record.mutate();
  }

  return (
    <Card>
      <CardHeader title="Admission" />
      <CardBody className="space-y-4 text-sm">
        <div className="flex items-center gap-2">
          {journey.contact.admission_stage ? (
            <>
              <AdmissionBadge stage={journey.contact.admission_stage} />
              <span className="text-xs text-muted">since {formatDate(journey.contact.admission_stage_on)}</span>
            </>
          ) : (
            <span className="text-muted">No stage recorded yet.</span>
          )}
        </div>

        <form onSubmit={submit} className="space-y-3">
          <div className="grid grid-cols-2 gap-2">
            <Field label="Stage" htmlFor="adm-stage">
              <Select id="adm-stage" value={stage} onChange={(e) => setStage(e.target.value as AdmissionStage)}>
                {Object.entries(STAGE_LABELS).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </Select>
            </Field>
            <Field label="On" htmlFor="adm-date">
              <Input
                id="adm-date"
                type="date"
                value={date}
                max={istToday()}
                onChange={(e) => setDate(e.target.value)}
                required
              />
            </Field>
          </div>
          {stage === "lost" ? (
            <Field label="Why" htmlFor="adm-reason">
              <Select id="adm-reason" value={reason} onChange={(e) => setReason(e.target.value as LostReason)}>
                {Object.entries(LOST_REASONS).map(([key, label]) => (
                  <option key={key} value={key}>
                    {label}
                  </option>
                ))}
              </Select>
            </Field>
          ) : (
            <Field label="Application or roll number" htmlFor="adm-ref" hint="Optional, to match the ERP.">
              <Input id="adm-ref" value={ref} maxLength={100} onChange={(e) => setRef(e.target.value)} />
            </Field>
          )}
          {record.error ? <ErrorBox error={record.error} /> : null}
          <Button type="submit" size="sm" variant="primary" loading={record.isPending}>
            Record {STAGE_LABELS[stage].toLowerCase()}
          </Button>
        </form>

        {records.data?.length ? (
          <ul className="space-y-2 border-t border-rule pt-3">
            {records.data.map((r) => (
              <li key={r.id} className="flex items-start justify-between gap-2 text-xs">
                <span className={r.voided_at ? "text-muted line-through" : "text-ink-2"}>
                  <span className="font-medium">{STAGE_LABELS[r.stage]}</span> {formatDate(r.occurred_on)}
                  {r.lost_reason ? ` · ${LOST_REASONS[r.lost_reason]}` : ""}
                  <span className="block text-muted no-underline">
                    {r.source === "import" ? "From the admissions sheet" : actorName(r.recorded_by)}
                    {r.attributed_campaign_id ? "" : " · no campaign credited"}
                  </span>
                </span>
                {r.voided_at ? (
                  <span className="text-muted">Withdrawn</span>
                ) : (
                  <Button
                    size="sm"
                    variant="ghost"
                    loading={withdraw.isPending && withdraw.variables === r.id}
                    onClick={() => withdraw.mutate(r.id)}
                  >
                    Withdraw
                  </Button>
                )}
              </li>
            ))}
          </ul>
        ) : null}
      </CardBody>
    </Card>
  );
}

function nextStage(current: AdmissionStage | null): AdmissionStage {
  if (current === "applied") return "fee_paid";
  if (current === "fee_paid") return "joined";
  return current === "joined" ? "joined" : "applied";
}
