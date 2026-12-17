// Growth and savings: visit attendance, admission stages, counsellors, lead sources, the Insights
// reports and bringing known people into a campaign. Paths follow
// backend/src/reachloop/api/growth_routes.py.

import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { request } from "./client";
import { isForbidden } from "./queries";
import type { AdmissionStage, LeadTier, Money, Timestamp, UUID, VisitBooking } from "./types";

const id = encodeURIComponent;

// --- Types -----------------------------------------------------------------------------------

export const LOST_REASONS = {
  chose_other_institution: "Chose another institution",
  fees: "Fees",
  distance: "Distance or transport",
  course_unavailable: "Course not offered",
  timing: "Timing or intake",
  not_eligible: "Not eligible",
  no_response: "Stopped responding",
  other: "Other",
} as const;
export type LostReason = keyof typeof LOST_REASONS;

export const STAGE_LABELS: Record<AdmissionStage, string> = {
  applied: "Applied",
  fee_paid: "Fee paid",
  joined: "Joined",
  lost: "Lost",
};

export const TIER_LABELS: Record<LeadTier, string> = { hot: "Hot", warm: "Warm", cold: "Cold" };

export interface AdmissionRecord {
  id: UUID;
  contact_id: UUID;
  stage: AdmissionStage;
  lost_reason: LostReason | null;
  /** YYYY-MM-DD */
  occurred_on: string;
  source: "console" | "import" | "api";
  recorded_by: string;
  external_ref: string | null;
  attributed_campaign_id: UUID | null;
  attribution_rule: string;
  voided_at: Timestamp | null;
  voided_by: string | null;
  created_at: Timestamp;
}

export interface AdmissionIn {
  stage: AdmissionStage;
  occurred_on: string;
  lost_reason?: LostReason | null;
  external_ref?: string | null;
}

export interface AdmissionImportReport {
  rows: number;
  recorded: number;
  already_recorded: number;
  unmatched: number;
  invalid: number;
  issues: { row: number; code: string; message: string }[];
}

export interface Counsellor {
  id: UUID;
  name: string;
  api_key_id: UUID | null;
  active: boolean;
  families: number;
  open_tasks: number;
  created_at: Timestamp;
}

/** A console key by name and role, to link to a counsellor. */
export interface ConsoleKey {
  id: UUID;
  name: string;
  key_prefix: string;
  role: string;
  created_at: Timestamp;
}

export interface GrowthSettings {
  minutes_per_connected_call: number;
  minutes_per_unanswered_dial: number;
  minutes_per_whatsapp_conversation: number;
  counsellor_hourly_cost_inr: Money;
  baseline_cost_per_admission_inr: Money | null;
  /** What one admission brings in during its first year, for the return shown on campaign results. */
  average_first_year_fee_inr: Money | null;
  auto_assign_hot_leads: boolean;
}

export type LeadSourceKind = "webhook" | "meta_lead_ads";

export interface LeadSource {
  id: UUID;
  campaign_id: UUID;
  name: string;
  kind: LeadSourceKind;
  token_prefix: string;
  meta_page_id: string | null;
  meta_form_ids: string[];
  status: "active" | "disabled";
  lead_count: number;
  last_lead_at: Timestamp | null;
  created_by: string;
  created_at: Timestamp;
  /** Only when the source was just made or its token rotated. */
  token: string | null;
}

export interface LeadSourceIn {
  campaign_id: UUID;
  name: string;
  kind: LeadSourceKind;
  meta_page_id?: string | null;
  meta_form_ids?: string[];
  meta_access_token?: string | null;
}

export interface LeadIntake {
  id: UUID;
  source_id: UUID;
  external_id: string | null;
  status: "accepted" | "rejected" | "failed";
  error: string | null;
  contact_id: UUID | null;
  received_at: Timestamp;
}

export interface PeopleFilter {
  from_campaign_id?: UUID | null;
  lead_tiers?: LeadTier[];
  admission_stages?: (AdmissionStage | "none")[];
  lost_reasons?: LostReason[];
  never_visited?: boolean;
  min_score?: number | null;
}

export interface ValueReport {
  days: number;
  work: {
    calls_connected: number;
    connected_minutes: number;
    dials_unanswered: number;
    whatsapp_conversations: number;
  };
  time_saved: {
    hours: string;
    value_inr: Money;
    assumptions: Pick<
      GrowthSettings,
      | "minutes_per_connected_call"
      | "minutes_per_unanswered_dial"
      | "minutes_per_whatsapp_conversation"
      | "counsellor_hourly_cost_inr"
    >;
  };
  spend_inr: { calls: Money; whatsapp: Money; total: Money };
  results: {
    visits_held: number;
    visits_attended: number;
    admissions_joined: number;
    cost_per_admission_inr: Money | null;
    baseline_cost_per_admission_inr: Money | null;
    saved_against_baseline_inr: Money | null;
  };
}

export interface ReasonsReport {
  days: number;
  campaign_id: UUID | null;
  objections: { category: string; label: string; count: number; share: number; examples: string[] }[];
  lost: { reason: string; label: string; count: number }[];
  competitors: { name: string; mentions: number }[];
}

export interface CallTimesReport {
  lookback_days: number;
  min_dials: number;
  bands: { band: string; dials: number; picked_up: number; rate: number | null; trusted: boolean }[];
  hours: { hour: number; dials: number; picked_up: number; rate: number | null }[];
}

export interface CounsellorReport {
  days: number;
  counsellors: {
    id: UUID;
    name: string;
    active: boolean;
    families: number;
    hot_families: number;
    tasks_done: number;
    tasks_open: number;
    tasks_overdue: number;
    median_hours_to_done: number | null;
    visits_attended: number;
    admissions_joined: number;
    join_rate: number | null;
  }[];
}

// --- Endpoints -------------------------------------------------------------------------------

export const growthApi = {
  // Attendance
  visitBookings: (query: { campaign_id?: UUID; unmarked?: boolean; limit?: number }) =>
    request<VisitBooking[]>("/v1/visit-bookings", { query: { ...query } }),
  markVisit: (bookingId: UUID, status: "attended" | "no_show", actualVisitors?: number | null) =>
    request<VisitBooking>(`/v1/visit-bookings/${id(bookingId)}`, {
      method: "PATCH",
      body: { status, actual_visitors: actualVisitors ?? null },
    }),
  markSlot: (slotId: UUID, status: "attended" | "no_show") =>
    request<{ marked: number }>(`/v1/visit-slots/${id(slotId)}/attendance`, { method: "POST", body: { status } }),
  unmarked: () => request<{ unmarked: number }>("/v1/visit-bookings-unmarked"),

  // Admission stages
  admissions: (contactId: UUID) => request<AdmissionRecord[]>(`/v1/contacts/${id(contactId)}/admissions`),
  recordAdmission: (contactId: UUID, body: AdmissionIn) =>
    request<{ record: AdmissionRecord; created: boolean }>(`/v1/contacts/${id(contactId)}/admissions`, {
      method: "POST",
      body,
    }),
  voidAdmission: (recordId: UUID) =>
    request<AdmissionRecord>(`/v1/admission-records/${id(recordId)}/void`, { method: "POST" }),
  importAdmissions: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<AdmissionImportReport>("/v1/admission-imports", { method: "POST", form, timeoutMs: 180_000 });
  },

  // Counsellors
  consoleKeys: () => request<ConsoleKey[]>("/v1/console-keys"),
  counsellors: () => request<Counsellor[]>("/v1/counsellors"),
  me: () => request<Counsellor | null>("/v1/counsellors/me"),
  createCounsellor: (body: { name: string; api_key_id?: UUID | null }) =>
    request<Counsellor>("/v1/counsellors", { method: "POST", body }),
  updateCounsellor: (counsellorId: UUID, body: { name?: string; api_key_id?: UUID | null; active?: boolean }) =>
    request<Counsellor>(`/v1/counsellors/${id(counsellorId)}`, { method: "PATCH", body }),
  assign: (contactId: UUID, counsellorId: UUID | null) =>
    request<{ contact_id: UUID; counsellor_id: UUID | null }>(`/v1/contacts/${id(contactId)}/counsellor`, {
      method: "PUT",
      body: { counsellor_id: counsellorId },
    }),
  tasksFor: (query: { status: string; assigned?: "mine" | "unassigned"; counsellor_id?: UUID; limit?: number }) =>
    request<import("./types").Task[]>("/v1/tasks", { query: { ...query } }),

  // Settings
  growthSettings: () => request<GrowthSettings>("/v1/growth-settings"),
  putGrowthSettings: (body: GrowthSettings) => request<GrowthSettings>("/v1/growth-settings", { method: "PUT", body }),

  // Lead sources
  leadSources: () => request<LeadSource[]>("/v1/lead-sources"),
  createLeadSource: (body: LeadSourceIn) => request<LeadSource>("/v1/lead-sources", { method: "POST", body }),
  updateLeadSource: (sourceId: UUID, body: { status?: "active" | "disabled"; rotate_token?: boolean }) =>
    request<LeadSource>(`/v1/lead-sources/${id(sourceId)}`, { method: "PATCH", body }),
  leadIntakes: (sourceId?: UUID, limit = 50) =>
    request<LeadIntake[]>("/v1/lead-intakes", { query: { source_id: sourceId, limit } }),

  // Insights
  value: (days: number) => request<ValueReport>("/v1/insights/value", { query: { days } }),
  reasons: (days: number, campaignId?: UUID) =>
    request<ReasonsReport>("/v1/insights/reasons", { query: { days, campaign_id: campaignId } }),
  callTimes: () => request<CallTimesReport>("/v1/insights/call-times"),
  counsellorReport: (days: number) => request<CounsellorReport>("/v1/insights/counsellors", { query: { days } }),

  // Bring known people into a campaign
  addPeople: (campaignId: UUID, filter: PeopleFilter, dryRun: boolean) =>
    request<{ matched: number; added: number }>(`/v1/campaigns/${id(campaignId)}/people`, {
      method: "POST",
      body: filter,
      query: { dry_run: dryRun },
    }),
};

// --- Query keys and hooks --------------------------------------------------------------------

export const growthKeys = {
  bookings: (campaignId: UUID | undefined, unmarked: boolean) =>
    ["visit-bookings", campaignId ?? "all", unmarked ? "unmarked" : "all"] as const,
  unmarked: ["visit-bookings", "unmarked-count"] as const,
  admissions: (contactId: UUID) => ["contacts", contactId, "admissions"] as const,
  counsellors: ["counsellors"] as const,
  consoleKeys: ["console-keys"] as const,
  me: ["counsellors", "me"] as const,
  growthSettings: ["growth-settings"] as const,
  leadSources: ["lead-sources"] as const,
  leadIntakes: ["lead-sources", "intakes"] as const,
  insights: ["insights"] as const,
  value: (days: number) => ["insights", "value", days] as const,
  reasons: (days: number, campaignId?: UUID) => ["insights", "reasons", days, campaignId ?? "all"] as const,
  callTimes: ["insights", "call-times"] as const,
  counsellorReport: (days: number) => ["insights", "counsellors", days] as const,
};

const noRetryOn403 = (failures: number, error: unknown) => failures < 2 && !isForbidden(error);

export const useBookings = (campaignId: UUID | undefined, unmarked: boolean) =>
  useQuery({
    queryKey: growthKeys.bookings(campaignId, unmarked),
    queryFn: () => growthApi.visitBookings({ campaign_id: campaignId, unmarked, limit: 500 }),
    placeholderData: keepPreviousData,
  });
export const useUnmarked = () =>
  useQuery({ queryKey: growthKeys.unmarked, queryFn: growthApi.unmarked, refetchInterval: 300_000 });
export const useAdmissions = (contactId: UUID) =>
  useQuery({ queryKey: growthKeys.admissions(contactId), queryFn: () => growthApi.admissions(contactId) });
export const useCounsellors = () => useQuery({ queryKey: growthKeys.counsellors, queryFn: growthApi.counsellors });
export const useConsoleKeys = () =>
  useQuery({ queryKey: growthKeys.consoleKeys, queryFn: growthApi.consoleKeys, retry: noRetryOn403 });
export const useMe = () => useQuery({ queryKey: growthKeys.me, queryFn: growthApi.me, staleTime: 300_000 });
export const useGrowthSettings = () =>
  useQuery({ queryKey: growthKeys.growthSettings, queryFn: growthApi.growthSettings });
export const useLeadSources = () =>
  useQuery({ queryKey: growthKeys.leadSources, queryFn: growthApi.leadSources, retry: noRetryOn403 });
export const useLeadIntakes = (enabled: boolean) =>
  useQuery({ queryKey: growthKeys.leadIntakes, queryFn: () => growthApi.leadIntakes(), enabled });
export const useValueReport = (days: number) =>
  useQuery({ queryKey: growthKeys.value(days), queryFn: () => growthApi.value(days) });
export const useReasonsReport = (days: number, campaignId?: UUID) =>
  useQuery({ queryKey: growthKeys.reasons(days, campaignId), queryFn: () => growthApi.reasons(days, campaignId) });
export const useCallTimes = () => useQuery({ queryKey: growthKeys.callTimes, queryFn: growthApi.callTimes });
export const useCounsellorReport = (days: number) =>
  useQuery({ queryKey: growthKeys.counsellorReport(days), queryFn: () => growthApi.counsellorReport(days) });
