// People: everyone in a campaign and the step each has reached, beside one person's whole journey.
// The list's filters live in the address, so a view can be shared and Back returns to it.

import { ChevronLeft, ChevronRight, Search, TriangleAlert, Users } from "lucide-react";
import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { Link, useLocation, useParams, useSearchParams } from "react-router";
import { STAGE_LABELS, useCounsellors } from "../../api/growth";
import { isForbidden, useCampaigns, useContacts } from "../../api/queries";
import type { AdmissionStage, JourneyRow, JourneyStage } from "../../api/types";
import { AdmissionBadge, LeadBadge } from "../../components/growth";
import { ErrorBox } from "../../components/feedback";
import { Badge, EmptyState, Input, Notice, PageHeader, Select, Spinner } from "../../components/ui";
import { cn } from "../../lib/cn";
import { formatCount, formatRelative, humanize } from "../../lib/format";
import { GROUP_NAMES, isFunnelGroup } from "../../lib/funnel";
import { isStage, STAGES, stageOf } from "../../lib/journey";
import { JourneyView } from "./JourneyView";

const PAGE = 50;

/** Six dots, one per stage, filled up to the stage reached. */
export function StageDots({ stage }: { stage: JourneyStage }) {
  const reached = STAGES.findIndex((s) => s.key === stage);
  return (
    <span className="inline-flex items-center gap-0.5" aria-hidden>
      {STAGES.map((s, i) => (
        <span
          key={s.key}
          className={cn(
            "h-1.5 w-3 rounded-pill",
            i <= reached ? (i === reached ? "bg-accent" : "bg-accent/45") : "bg-paper-3",
          )}
        />
      ))}
    </span>
  );
}

function PersonRow({ row, selected, search }: { row: JourneyRow; selected: boolean; search: string }) {
  const stage = stageOf(row.stage);
  return (
    <li>
      <Link
        to={{ pathname: `/people/${row.contact_id}`, search }}
        aria-current={selected ? "page" : undefined}
        data-person-row
        className={cn(
          "block border-b border-rule px-4 py-3 outline-none transition-colors duration-(--dur-micro)",
          "focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-focus",
          selected ? "bg-accent-soft" : "hover:bg-paper-2 active:bg-paper-3",
        )}
      >
        <div className="flex items-baseline justify-between gap-2">
          <span className={cn("truncate text-sm font-medium", row.name ? "text-ink" : "text-muted italic")}>
            {row.name ?? "No name"}
          </span>
          <span className="shrink-0 text-xs text-muted">{formatRelative(row.last_activity_at)}</span>
        </div>
        <div className="mt-0.5 flex items-center justify-between gap-2 text-xs text-muted">
          <span className="truncate">
            <span className="font-mono">{row.phone_masked.slice(-4).padStart(8, "•")}</span> · {row.campaign_name}
          </span>
          {row.open_tasks > 0 && (
            <Badge tone="amber">
              {row.open_tasks} task{row.open_tasks === 1 ? "" : "s"}
            </Badge>
          )}
        </div>
        <div className="mt-2 flex items-center justify-between gap-2">
          <span className="flex items-center gap-2">
            <StageDots stage={row.stage} />
            <span className="text-xs font-medium text-ink-2">{stage.label}</span>
          </span>
          <span className="flex items-center gap-1">
            {row.heavy_use && <Badge tone="red">Heavy use</Badge>}
            {row.opted_out && <Badge tone="red">Opted out</Badge>}
            <AdmissionBadge stage={row.admission_stage} />
            <LeadBadge tier={row.lead_tier} score={row.lead_score} />
            {!row.lead_tier && row.latest_outcome && <Badge tone="gray">{humanize(row.latest_outcome)}</Badge>}
          </span>
        </div>
        {row.counsellor_name ? <div className="mt-1 text-xs text-muted">With {row.counsellor_name}</div> : null}
      </Link>
    </li>
  );
}

/** Up and Down move between people in the list, as in a mail inbox. */
function moveFocus(event: KeyboardEvent<HTMLUListElement>) {
  if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
  const rows = [...event.currentTarget.querySelectorAll<HTMLElement>("[data-person-row]")];
  const index = rows.indexOf(document.activeElement as HTMLElement);
  const next = rows[index + (event.key === "ArrowDown" ? 1 : -1)];
  if (next) {
    event.preventDefault();
    next.focus();
  }
}

function PeopleList({ selectedId }: { selectedId: string | undefined }) {
  const [params, setParams] = useSearchParams();
  const location = useLocation();
  const campaigns = useCampaigns();
  const stageParam = params.get("stage");
  const stage = isStage(stageParam) ? stageParam : undefined;
  const campaignId = params.get("campaign") ?? undefined;
  const tierParam = params.get("tier");
  const leadTier = tierParam === "hot" || tierParam === "warm" || tierParam === "cold" ? tierParam : undefined;
  const admParam = params.get("admission");
  const admissionStage =
    admParam && (admParam === "none" || admParam in STAGE_LABELS) ? (admParam as AdmissionStage | "none") : undefined;
  const counsellorId = params.get("counsellor") ?? undefined;
  // A funnel group from a campaign's Results tab: where these families stopped in that campaign.
  const funnelParam = params.get("funnel");
  const funnelGroup = campaignId && isFunnelGroup(funnelParam) ? funnelParam : undefined;
  const counsellors = useCounsellors();
  const heavy = params.get("heavy") === "1";
  const offset = Math.max(0, Number(params.get("from") ?? 0) || 0);
  const q = params.get("q") ?? "";
  const [typed, setTyped] = useState(q);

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

  // The search goes into the address once typing pauses, so each key does not start a request.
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

  const people = useContacts({
    campaign_id: campaignId,
    stage,
    heavy_use: heavy || undefined,
    q: q || undefined,
    lead_tier: leadTier,
    admission_stage: admissionStage,
    counsellor_id: counsellorId,
    funnel_group: funnelGroup,
    limit: PAGE,
    offset,
  });
  const heavyCount = people.data?.heavy_use_count ?? 0;
  const data = people.data;
  const total = data ? Object.values(data.stage_counts).reduce((a, b) => a + b, 0) : 0;

  if (isForbidden(people.error)) {
    return (
      <Notice tone="amber" title="Not available for your role" className="m-4">
        People and their conversations need the counsellor, reviewer, campaign manager, admin or owner role.
      </Notice>
    );
  }

  return (
    <div className="flex h-full flex-col">
      <div className="space-y-3 border-b border-rule p-4">
        {funnelGroup ? (
          <div className="flex items-start justify-between gap-3 rounded-card bg-accent-soft px-3 py-2 text-sm">
            <span className="min-w-0 text-ink">
              <span className="font-medium">{GROUP_NAMES[funnelGroup]}</span>
              <span className="block text-xs text-ink-2">
                From the results of {campaigns.data?.find((c) => c.id === campaignId)?.name ?? "this campaign"}
              </span>
            </span>
            <button
              type="button"
              className="shrink-0 text-sm font-medium text-accent hover:text-accent-strong"
              onClick={() => set({ funnel: undefined, from: undefined })}
            >
              Show everyone
            </button>
          </div>
        ) : null}
        <div className="relative">
          <Search
            className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted"
            aria-hidden
          />
          <Input
            type="search"
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
            placeholder="Name or last 4 digits"
            aria-label="Search people"
            className="pl-9"
          />
        </div>
        <Select
          aria-label="Campaign"
          value={campaignId ?? ""}
          // A funnel group belongs to one campaign, so choosing another campaign drops it.
          onChange={(e) => set({ campaign: e.target.value || undefined, funnel: undefined, from: undefined })}
        >
          <option value="">All campaigns</option>
          {campaigns.data?.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name}
            </option>
          ))}
        </Select>
        <details
          open={leadTier || admissionStage || counsellorId ? true : undefined}
          className="group rounded-control [&[open]>summary]:mb-2"
        >
          <summary className="flex h-8 cursor-pointer list-none items-center gap-1.5 rounded-control text-sm font-medium text-ink-2 hover:text-ink [&::-webkit-details-marker]:hidden">
            <ChevronRight
              className="size-4 group-open:rotate-90 motion-safe:transition-transform motion-safe:duration-(--dur-micro)"
              aria-hidden
            />
            More filters
            {[leadTier, admissionStage, counsellorId].filter(Boolean).length > 0 && (
              <span className="rounded-tag bg-accent-soft px-1.5 text-xs leading-5 text-accent-strong tabular-nums">
                {[leadTier, admissionStage, counsellorId].filter(Boolean).length}
                <span className="sr-only"> set</span>
              </span>
            )}
          </summary>
          <div className="grid grid-cols-2 gap-2">
            <Select
              aria-label="Lead"
              value={leadTier ?? ""}
              onChange={(e) => set({ tier: e.target.value || undefined, from: undefined })}
            >
              <option value="">Any lead</option>
              <option value="hot">Hot</option>
              <option value="warm">Warm</option>
              <option value="cold">Cold</option>
            </Select>
            <Select
              aria-label="Admission"
              value={admissionStage ?? ""}
              onChange={(e) => set({ admission: e.target.value || undefined, from: undefined })}
            >
              <option value="">Any stage</option>
              <option value="none">No stage yet</option>
              {Object.entries(STAGE_LABELS).map(([key, label]) => (
                <option key={key} value={key}>
                  {label}
                </option>
              ))}
            </Select>
            <Select
              aria-label="Counsellor"
              className="col-span-2"
              value={counsellorId ?? ""}
              onChange={(e) => set({ counsellor: e.target.value || undefined, from: undefined })}
            >
              <option value="">Any counsellor</option>
              {counsellors.data?.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </Select>
          </div>
        </details>
        <div role="group" aria-label="Step reached" className="flex flex-wrap gap-1.5">
          <StageChip
            label="All"
            count={total}
            active={!stage}
            onClick={() => set({ stage: undefined, from: undefined })}
          />
          {STAGES.map((s) => (
            <StageChip
              key={s.key}
              label={s.label}
              title={s.long}
              count={data?.stage_counts[s.key] ?? 0}
              active={stage === s.key}
              onClick={() => set({ stage: stage === s.key ? undefined : s.key, from: undefined })}
            />
          ))}
        </div>
        {(heavyCount > 0 || heavy) && (
          <div role="group" aria-label="Warnings">
            <StageChip
              label="Heavy use"
              title="People whose own calls to your line or WhatsApp messages to the assistant reached a limit"
              count={heavyCount}
              active={heavy}
              warn
              onClick={() => set({ heavy: heavy ? undefined : "1", from: undefined })}
            />
          </div>
        )}
      </div>

      <div className={cn("min-h-0 flex-1 overflow-y-auto", people.isPlaceholderData && "opacity-60")}>
        {people.isLoading ? (
          <Spinner label="Loading people" />
        ) : people.error ? (
          <div className="p-4">
            <ErrorBox error={people.error} />
          </div>
        ) : data && data.items.length ? (
          // Arrow keys move between the links inside the list.
          // oxlint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
          <ul aria-label="People" onKeyDown={moveFocus}>
            {data.items.map((row) => (
              <PersonRow
                key={`${row.contact_id}:${row.campaign_id}`}
                row={row}
                selected={row.contact_id === selectedId}
                search={location.search}
              />
            ))}
          </ul>
        ) : (
          <EmptyState
            icon={<Users />}
            title={
              q || stage || heavy || leadTier || admissionStage || counsellorId || funnelGroup
                ? "Nobody matches"
                : "No people yet"
            }
          >
            {q || stage || heavy || leadTier || admissionStage || counsellorId || funnelGroup
              ? "Try another name, the last four digits of the number, or a different step."
              : "People appear here when a contact list is imported into a campaign."}
          </EmptyState>
        )}
      </div>

      {data && data.total > PAGE && (
        <div className="flex items-center justify-between border-t border-rule px-4 py-2 text-xs text-muted">
          <span className="tabular-nums">
            {formatCount(offset + 1)} to {formatCount(Math.min(offset + PAGE, data.total))} of {formatCount(data.total)}
          </span>
          <span className="flex gap-1">
            <PageButton
              label="Previous page"
              disabled={offset === 0}
              onClick={() => set({ from: offset - PAGE > 0 ? String(offset - PAGE) : undefined })}
            >
              <ChevronLeft className="size-4" aria-hidden />
            </PageButton>
            <PageButton
              label="Next page"
              disabled={offset + PAGE >= data.total}
              onClick={() => set({ from: String(offset + PAGE) })}
            >
              <ChevronRight className="size-4" aria-hidden />
            </PageButton>
          </span>
        </div>
      )}
    </div>
  );
}

export function PageButton({
  label,
  disabled,
  onClick,
  children,
}: {
  label: string;
  disabled: boolean;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      disabled={disabled}
      onClick={onClick}
      className="inline-flex size-8 items-center justify-center rounded-control text-ink-2 hover:bg-paper-3 hover:text-ink active:bg-paper-3 disabled:cursor-not-allowed disabled:opacity-40"
    >
      {children}
    </button>
  );
}

function StageChip({
  label,
  title,
  count,
  active,
  warn = false,
  onClick,
}: {
  label: string;
  title?: string;
  count: number;
  active: boolean;
  /** A warning rather than a step: tinted red while it has people in it. */
  warn?: boolean;
  onClick: () => void;
}) {
  const alarm = warn && count > 0 && !active;
  return (
    <button
      type="button"
      title={title}
      aria-pressed={active}
      onClick={onClick}
      className={cn(
        "inline-flex h-8 items-center gap-1.5 rounded-pill px-3 text-xs font-medium",
        "ring-1 ring-inset transition-colors duration-(--dur-micro)",
        active
          ? "bg-accent text-accent-ink ring-accent"
          : alarm
            ? "bg-error-soft text-error ring-error/30 hover:ring-error/60"
            : "bg-paper text-ink-2 ring-rule hover:bg-paper-2 hover:text-ink active:bg-paper-3",
      )}
    >
      {warn && <TriangleAlert className="size-3" aria-hidden />}
      {label}
      <span className={cn("tabular-nums", active ? "text-accent-ink/80" : alarm ? "text-error" : "text-muted")}>
        {formatCount(count)}
      </span>
    </button>
  );
}

export function People() {
  const { contactId } = useParams();
  const location = useLocation();
  return (
    <>
      <PageHeader
        title="People"
        description="Everyone your campaigns reach, and how far each has come: called, reached, messaged, replied, visit booked. Open a person to read their calls and WhatsApp messages in order."
      />
      <div className="grid gap-6 lg:grid-cols-[22rem_minmax(0,1fr)]">
        <div
          className={cn(
            "overflow-hidden rounded-card border border-rule bg-paper",
            "lg:sticky lg:top-6 lg:h-[calc(100vh-3rem)] lg:self-start",
            contactId && "max-lg:hidden",
          )}
        >
          <PeopleList selectedId={contactId} />
        </div>
        <div className={cn("min-w-0", !contactId && "max-lg:hidden")}>
          {contactId ? (
            <>
              <Link
                to={{ pathname: "/people", search: location.search }}
                className="mb-4 inline-flex items-center gap-1 text-sm text-muted hover:text-ink lg:hidden"
              >
                <ChevronLeft className="size-4" aria-hidden /> All people
              </Link>
              <JourneyView key={contactId} contactId={contactId} />
            </>
          ) : (
            <div className="rounded-card border border-dashed border-rule">
              <EmptyState icon={<Users />} title="Choose a person">
                Their journey opens here: each step from enquiry to visit, every call with its transcript, and every
                WhatsApp message, in the order they happened.
              </EmptyState>
            </div>
          )}
        </div>
      </div>
    </>
  );
}
