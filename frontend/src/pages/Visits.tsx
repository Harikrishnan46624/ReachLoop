import { useMutation, useQueryClient } from "@tanstack/react-query";
import { CalendarDays, Plus } from "lucide-react";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { api } from "../api/endpoints";
import { keys, LIST_LIMITS, useCampaigns, useVisitBookings, useVisitSlots } from "../api/queries";
import type { VisitSlot } from "../api/types";
import { ErrorBox, useToast } from "../components/feedback";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Checkbox,
  Dialog,
  EmptyState,
  Field,
  Input,
  ListLimitNotice,
  PageHeader,
  Select,
  Spinner,
  StatusBadge,
} from "../components/ui";
import { formatDateTime, formatTime, istLocalToIso, isoToIstLocal, shortId } from "../lib/format";
import { useNow } from "../lib/hooks";

function nextMorning(): string {
  const tomorrow = new Date(Date.now() + 24 * 60 * 60 * 1000);
  return `${isoToIstLocal(tomorrow.toISOString()).slice(0, 10)}T10:00`;
}

function NewSlotDialog({ open, onClose }: { open: boolean; onClose: () => void }) {
  const campaigns = useCampaigns();
  const queryClient = useQueryClient();
  const toast = useToast();
  const [label, setLabel] = useState("Campus visit");
  const [campaignId, setCampaignId] = useState("");
  const [start, setStart] = useState(nextMorning);
  const [minutes, setMinutes] = useState(60);
  const [capacity, setCapacity] = useState(10);
  const [repeat, setRepeat] = useState(1);

  const create = useMutation({
    mutationFn: async () => {
      const first = new Date(istLocalToIso(start)).getTime();
      // Back-to-back slots: one request per slot, in order.
      for (let i = 0; i < repeat; i++) {
        const startsAt = new Date(first + i * minutes * 60_000).toISOString();
        const endsAt = new Date(first + (i + 1) * minutes * 60_000).toISOString();
        await api.createVisitSlot({
          label: label.trim(),
          campaign_id: campaignId || null,
          starts_at: istLocalToIso(isoToIstLocal(startsAt)),
          ends_at: istLocalToIso(isoToIstLocal(endsAt)),
          capacity,
        });
      }
      return repeat;
    },
    onSuccess: (count) => {
      toast(`${count} slot${count === 1 ? "" : "s"} added.`);
      onClose();
    },
    onSettled: () => queryClient.invalidateQueries({ queryKey: keys.visitSlots }),
  });

  function submit(event: FormEvent) {
    event.preventDefault();
    create.mutate();
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="Add visit slots"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form="new-slot" loading={create.isPending}>
            Add {repeat > 1 ? `${repeat} slots` : "slot"}
          </Button>
        </>
      }
    >
      <form id="new-slot" onSubmit={submit} className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2">
          <Field label="Label" htmlFor="slot-label" hint="The agent reads this to parents.">
            <Input id="slot-label" value={label} maxLength={100} onChange={(e) => setLabel(e.target.value)} required />
          </Field>
          <Field label="Campaign" htmlFor="slot-campaign" hint="Leave open to any campaign.">
            <Select id="slot-campaign" value={campaignId} onChange={(e) => setCampaignId(e.target.value)}>
              <option value="">Any campaign</option>
              {campaigns.data?.map((c) => (
                <option key={c.id} value={c.id}>
                  {c.name}
                </option>
              ))}
            </Select>
          </Field>
          <Field label="Starts (IST)" htmlFor="slot-start">
            <Input
              id="slot-start"
              type="datetime-local"
              value={start}
              onChange={(e) => setStart(e.target.value)}
              required
            />
          </Field>
          <Field label="Length (minutes)" htmlFor="slot-length">
            <Input
              id="slot-length"
              type="number"
              min={15}
              max={480}
              step={15}
              value={minutes}
              onChange={(e) => setMinutes(Number(e.target.value))}
              required
            />
          </Field>
          <Field label="Places per slot" htmlFor="slot-capacity" hint="Bookings, not visitors.">
            <Input
              id="slot-capacity"
              type="number"
              min={1}
              max={500}
              value={capacity}
              onChange={(e) => setCapacity(Number(e.target.value))}
              required
            />
          </Field>
          <Field label="Slots in a row" htmlFor="slot-repeat" hint="For example 4 one-hour slots from 10:00.">
            <Input
              id="slot-repeat"
              type="number"
              min={1}
              max={12}
              value={repeat}
              onChange={(e) => setRepeat(Math.min(12, Math.max(1, Number(e.target.value))))}
            />
          </Field>
        </div>
        {create.error ? <ErrorBox error={create.error} title="Not every slot was added" /> : null}
      </form>
    </Dialog>
  );
}

function SlotRow({ slot, campaignName }: { slot: VisitSlot; campaignName: string }) {
  const queryClient = useQueryClient();
  const toast = useToast();
  const [capacity, setCapacity] = useState(slot.capacity);
  const update = useMutation({
    mutationFn: (body: { status?: "open" | "closed"; capacity?: number }) => api.updateVisitSlot(slot.id, body),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: keys.visitSlots });
      toast("Slot updated.");
    },
    onError: (error) => {
      setCapacity(slot.capacity);
      toast(error.message, "error");
    },
  });
  const full = slot.booked >= slot.capacity;
  return (
    <tr>
      <td>
        <div className="font-medium text-ink">{slot.label}</div>
        <div className="text-xs text-muted">{campaignName}</div>
      </td>
      <td className="whitespace-nowrap">
        {formatDateTime(slot.starts_at)}
        <div className="text-xs text-muted">to {formatTime(slot.ends_at)}</div>
      </td>
      <td className="w-48">
        <div className="flex items-center gap-2">
          <div
            className="h-2 flex-1 rounded bg-accent-soft"
            role="img"
            aria-label={`${slot.booked} of ${slot.capacity} booked`}
          >
            {slot.booked > 0 && (
              <div
                className="h-full rounded bg-accent"
                style={{ width: `${Math.min(100, (slot.booked / slot.capacity) * 100)}%` }}
              />
            )}
          </div>
          <span className="text-xs whitespace-nowrap text-ink-2 tabular-nums">
            {slot.booked} / {slot.capacity}
          </span>
        </div>
      </td>
      <td>
        {slot.status === "closed" ? (
          <Badge>Closed</Badge>
        ) : full ? (
          <Badge tone="amber">Full</Badge>
        ) : (
          <Badge tone="green">Open</Badge>
        )}
      </td>
      <td className="whitespace-nowrap">
        <form
          className="inline-flex items-center gap-1"
          onSubmit={(e) => {
            e.preventDefault();
            if (capacity !== slot.capacity) update.mutate({ capacity });
          }}
        >
          <Input
            aria-label="Places"
            type="number"
            min={Math.max(1, slot.booked)}
            max={500}
            className="w-20 py-1"
            value={capacity}
            onChange={(e) => setCapacity(Number(e.target.value))}
          />
          {capacity !== slot.capacity && (
            <Button size="sm" type="submit" loading={update.isPending}>
              Save
            </Button>
          )}
        </form>
      </td>
      <td className="text-right">
        <Button
          size="sm"
          variant="ghost"
          loading={update.isPending && !!update.variables?.status}
          onClick={() => update.mutate({ status: slot.status === "open" ? "closed" : "open" })}
        >
          {slot.status === "open" ? "Close" : "Reopen"}
        </Button>
      </td>
    </tr>
  );
}

export function Visits() {
  const slots = useVisitSlots();
  const campaigns = useCampaigns();
  const [campaignFilter, setCampaignFilter] = useState("");
  const bookings = useVisitBookings(campaignFilter || undefined);
  const [open, setOpen] = useState(false);
  const [showPast, setShowPast] = useState(false);
  const now = useNow();
  const campaignName = (id: string | null) =>
    id ? (campaigns.data?.find((c) => c.id === id)?.name ?? "Campaign") : "Any campaign";
  const visible = (slots.data ?? []).filter((s) => showPast || new Date(s.ends_at).getTime() >= now);
  const slotById = new Map((slots.data ?? []).map((s) => [s.id, s]));

  return (
    <>
      <PageHeader
        title="Campus visits"
        description="The agent offers open slots to interested parents and books them during the call. All times are IST."
        actions={
          <Button variant="primary" icon={<Plus className="size-4" />} onClick={() => setOpen(true)}>
            Add slots
          </Button>
        }
      />
      <div className="space-y-6">
        <ListLimitNotice shown={slots.data?.length ?? 0} limit={LIST_LIMITS.visitSlots} what="slots" />
        <ListLimitNotice shown={bookings.data?.length ?? 0} limit={LIST_LIMITS.visitBookings} what="bookings" />
        <Card>
          <CardHeader
            title="Slots"
            actions={
              <Checkbox checked={showPast} onChange={(e) => setShowPast(e.target.checked)} label="Show past slots" />
            }
          />
          {slots.isLoading ? (
            <Spinner />
          ) : slots.error ? (
            <CardBody>
              <ErrorBox error={slots.error} />
            </CardBody>
          ) : visible.length ? (
            <div className="overflow-x-auto">
              <table className="table">
                <thead>
                  <tr>
                    <th>Slot</th>
                    <th>When</th>
                    <th>Booked</th>
                    <th>Status</th>
                    <th>Places</th>
                    <th>
                      <span className="sr-only">Actions</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {visible.map((slot) => (
                    <SlotRow
                      key={`${slot.id}-${slot.capacity}`}
                      slot={slot}
                      campaignName={campaignName(slot.campaign_id)}
                    />
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState
              icon={<CalendarDays className="size-8" />}
              title="No upcoming slots"
              action={
                <Button variant="primary" onClick={() => setOpen(true)}>
                  Add slots
                </Button>
              }
            >
              Without open slots the agent cannot book visits; it offers a counsellor call instead.
            </EmptyState>
          )}
        </Card>

        <Card>
          <CardHeader
            title="Bookings"
            actions={
              <Select
                aria-label="Campaign"
                value={campaignFilter}
                onChange={(e) => setCampaignFilter(e.target.value)}
                className="w-56 py-1.5"
              >
                <option value="">All campaigns</option>
                {campaigns.data?.map((c) => (
                  <option key={c.id} value={c.id}>
                    {c.name}
                  </option>
                ))}
              </Select>
            }
          />
          {bookings.isLoading ? (
            <Spinner />
          ) : bookings.error ? (
            <CardBody>
              <ErrorBox error={bookings.error} />
            </CardBody>
          ) : bookings.data?.length ? (
            <div className="overflow-x-auto">
              <table className="table">
                <thead>
                  <tr>
                    <th>Visit</th>
                    <th>Contact</th>
                    <th>Visitors</th>
                    <th>Status</th>
                    <th>Booked</th>
                    <th>Call</th>
                  </tr>
                </thead>
                <tbody>
                  {bookings.data.map((b) => {
                    const slot = slotById.get(b.slot_id);
                    return (
                      <tr key={b.id}>
                        <td>
                          {slot ? (
                            <>
                              {formatDateTime(slot.starts_at)}
                              <div className="text-xs text-muted">{slot.label}</div>
                            </>
                          ) : (
                            shortId(b.slot_id)
                          )}
                        </td>
                        <td className="font-mono text-xs">
                          <Link to={`/people/${b.contact_id}`} className="text-accent-strong hover:underline">
                            {shortId(b.contact_id)}
                          </Link>
                        </td>
                        <td className="tabular-nums">{b.visitors}</td>
                        <td>
                          <StatusBadge status={b.status} />
                        </td>
                        <td className="text-muted">{formatDateTime(b.created_at)}</td>
                        <td>
                          {b.call_attempt_id ? (
                            <Link
                              to={`/calls/${b.call_attempt_id}`}
                              className="text-sm font-medium text-accent hover:text-accent-strong"
                            >
                              Open
                            </Link>
                          ) : (
                            "—"
                          )}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          ) : (
            <EmptyState title="No bookings yet">Visits the agent books appear here.</EmptyState>
          )}
        </Card>
      </div>
      <NewSlotDialog key={String(open)} open={open} onClose={() => setOpen(false)} />
    </>
  );
}
