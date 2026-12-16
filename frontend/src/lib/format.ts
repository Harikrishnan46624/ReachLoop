// Display helpers. Calling windows, visit slots and every rule in the product run on India
// Standard Time, so times are shown and entered in IST whatever the browser's own zone is.

export const IST = "Asia/Kolkata";
const IST_OFFSET = "+05:30";

const dateTime = new Intl.DateTimeFormat("en-IN", {
  timeZone: IST,
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "numeric",
  minute: "2-digit",
});
const dateOnly = new Intl.DateTimeFormat("en-IN", {
  timeZone: IST,
  weekday: "short",
  day: "numeric",
  month: "short",
  year: "numeric",
});
const timeOnly = new Intl.DateTimeFormat("en-IN", { timeZone: IST, hour: "numeric", minute: "2-digit" });
const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 2 });
const count = new Intl.NumberFormat("en-IN");

export function formatDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : `${dateTime.format(date)} IST`;
}

export function formatDate(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : dateOnly.format(date);
}

const dayMonth = new Intl.DateTimeFormat("en-IN", { timeZone: IST, day: "numeric", month: "short" });

/** "9 Dec": for tight spaces, where the year is plain from context. */
export function formatDayMonth(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : dayMonth.format(date);
}

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : timeOnly.format(date);
}

/** "in 12 min", "3 h ago", "2 d ago". */
export function formatRelative(iso: string | null | undefined, now: number = Date.now()): string {
  if (!iso) return "—";
  const diff = new Date(iso).getTime() - now;
  if (Number.isNaN(diff)) return iso;
  const minutes = Math.round(Math.abs(diff) / 60_000);
  let span: string;
  if (minutes < 1) return diff >= 0 ? "now" : "just now";
  if (minutes < 60) span = `${minutes} min`;
  else if (minutes < 60 * 24) span = `${Math.round(minutes / 60)} h`;
  else span = `${Math.round(minutes / (60 * 24))} d`;
  return diff >= 0 ? `in ${span}` : `${span} ago`;
}

export function formatInr(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === "") return "—";
  const amount = typeof value === "number" ? value : Number(value);
  return Number.isFinite(amount) ? inr.format(amount) : String(value);
}

export function formatCount(value: number | null | undefined): string {
  return value === null || value === undefined ? "—" : count.format(value);
}

export function formatPercent(ratio: number | null | undefined, digits = 0): string {
  if (ratio === null || ratio === undefined || !Number.isFinite(ratio)) return "—";
  return `${(ratio * 100).toFixed(digits)}%`;
}

export function formatDuration(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "—";
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return m ? `${m} min ${s} s` : `${s} s`;
}

export function formatBytes(bytes: number | null | undefined): string {
  if (bytes === null || bytes === undefined) return "—";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** "not_interested" → "Not interested". */
export function humanize(key: string | null | undefined): string {
  if (!key) return "—";
  const words = key.replace(/[_-]+/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export function shortId(id: string | null | undefined): string {
  return id ? id.slice(0, 8) : "—";
}

const SYSTEM_ACTORS: Record<string, string> = {
  reachloop: "ReachLoop",
  "operator-cli": "Platform operator",
  "voice-agent": "Voice agent",
};

/** An audit actor reference ("api_key:<uuid>", "system:reachloop", "agent:voice-agent") in words. */
export function actorName(ref: string | null | undefined): string {
  if (!ref) return "—";
  const [type, id = ""] = ref.split(/:(.*)/s);
  if (type === "api_key") return `API key ${shortId(id)}`;
  if (type === "user") return `User ${shortId(id)}`;
  // A platform admin acting inside the workspace: always shown, so a school sees every visit.
  if (type === "platform") return `ReachLoop support (${shortId(id)})`;
  if (type === "system" || type === "agent") return SYSTEM_ACTORS[id] ?? humanize(id);
  return ref;
}

/** A datetime-local value ("2026-12-12T10:00"), read as IST, to ISO 8601 with the IST offset. */
export function istLocalToIso(local: string): string {
  const withSeconds = local.length === 16 ? `${local}:00` : local;
  return `${withSeconds}${IST_OFFSET}`;
}

/** ISO 8601 to a datetime-local value in IST. */
export function isoToIstLocal(iso: string): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: IST,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(new Date(iso));
  const get = (type: string) => parts.find((p) => p.type === type)?.value ?? "00";
  return `${get("year")}-${get("month")}-${get("day")}T${get("hour")}:${get("minute")}`;
}

/** Today in IST as a date input value ("2026-12-08"). */
export function istToday(now: number = Date.now()): string {
  return isoToIstLocal(new Date(now).toISOString()).slice(0, 10);
}

/** Whole days from one date input value to another ("2026-12-01" to "2026-12-08" is 7). */
export function daysBetween(from: string, to: string): number {
  return Math.round((Date.parse(to) - Date.parse(from)) / 86_400_000);
}

/** "10:00:00" → "10:00", for time inputs. */
export function trimSeconds(time: string): string {
  return time.length >= 5 ? time.slice(0, 5) : time;
}
