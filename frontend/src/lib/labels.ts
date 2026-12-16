// Plain-language names for the API's codes.

import type { LanguageCode, Weekday } from "../api/types";

export const LANGUAGES: Record<LanguageCode, string> = {
  "en-IN": "English",
  "hi-IN": "Hindi",
  "ml-IN": "Malayalam",
  "ta-IN": "Tamil",
  "te-IN": "Telugu",
  "kn-IN": "Kannada",
  "mr-IN": "Marathi",
  "bn-IN": "Bengali",
  "gu-IN": "Gujarati",
  "pa-IN": "Punjabi",
  "od-IN": "Odia",
};

export const LANGUAGE_CODES = Object.keys(LANGUAGES) as LanguageCode[];

export function languageName(code: string | null | undefined): string {
  if (!code) return "—";
  return LANGUAGES[code as LanguageCode] ?? code;
}

export const WEEKDAYS: { key: Weekday; label: string }[] = [
  { key: "mon", label: "Mon" },
  { key: "tue", label: "Tue" },
  { key: "wed", label: "Wed" },
  { key: "thu", label: "Thu" },
  { key: "fri", label: "Fri" },
  { key: "sat", label: "Sat" },
  { key: "sun", label: "Sun" },
];

export const SECTORS = [
  "education",
  "banking_insurance_finance",
  "real_estate",
  "health",
  "consumer_goods",
  "communication_it",
  "tourism_leisure",
  "food_beverages",
  "automobile",
  "other",
] as const;

/** Why a contact cannot be dialled now: domain/compliance/eligibility.py, Block. */
export const BLOCK_REASONS: Record<string, { label: string; permanent: boolean }> = {
  contact_invalid: { label: "Number is not valid", permanent: true },
  opted_out: { label: "Opted out", permanent: true },
  caller_id_series_mismatch: { label: "Caller ID series does not fit the campaign type", permanent: false },
  caller_id_not_declared: { label: "Caller ID not declared", permanent: false },
  dnd_not_checked: { label: "DND status not checked in the last 24 hours", permanent: false },
  dnd_registered: { label: "Registered on DND", permanent: true },
  no_consent_or_enquiry: { label: "No consent or enquiry on record", permanent: true },
  enquiry_period_expired: { label: "Enquiry older than 7 days, no consent", permanent: true },
  no_attempts_left: { label: "All attempts used", permanent: true },
  outside_legal_window: { label: "Outside 09:00–21:00 IST", permanent: false },
  outside_campaign_window: { label: "Outside the campaign's calling window", permanent: false },
  band_already_tried: { label: "This time band already tried", permanent: false },
};

/** Publish checks: domain/campaigns/publish_checks.py. Each says where it is fixed. */
export const PUBLISH_FIXES: Record<string, { where: string; to: string }> = {
  institution_name_missing: { where: "Setup › Basics", to: "setup" },
  a2p_not_declared: { where: "Settings › Compliance", to: "/settings?tab=compliance" },
  service_needs_regulated_entity: { where: "Setup › Basics (campaign type)", to: "setup" },
  caller_id_missing: { where: "Setup › Caller IDs and knowledge", to: "setup" },
  caller_id_unknown: { where: "Setup › Caller IDs and knowledge", to: "setup" },
  caller_id_inactive: { where: "Settings › Compliance", to: "/settings?tab=compliance" },
  caller_id_not_declared: { where: "Settings › Compliance", to: "/settings?tab=compliance" },
  caller_id_series_mismatch: { where: "Setup › Caller IDs and knowledge", to: "setup" },
  knowledge_missing: { where: "Setup › Caller IDs and knowledge", to: "setup" },
  knowledge_not_approved: { where: "Knowledge", to: "/knowledge" },
  whatsapp_template_not_approved: { where: "Settings › WhatsApp", to: "/settings?tab=whatsapp" },
};

export const SYSTEM_OUTCOMES: Record<string, string> = {
  connected: "Connected",
  no_answer: "No answer",
  busy: "Busy",
  voicemail: "Voicemail",
  call_back_later: "Call back later",
  do_not_call: "Do not call",
  trunk_failure: "Trunk failure",
  platform_failure: "Platform failure",
};

export const CONTACT_STATUSES: Record<string, string> = {
  pending: "Waiting to be called",
  in_progress: "In progress",
  done: "Done",
  stopped: "Stopped",
};

export const IMPORT_COUNTS: { key: string; label: string }[] = [
  { key: "added_to_campaign", label: "Added to the campaign" },
  { key: "created", label: "New contacts" },
  { key: "refreshed", label: "Existing contacts updated" },
  { key: "unchanged", label: "Existing contacts unchanged" },
  { key: "already_in_campaign", label: "Already in the campaign" },
  { key: "whatsapp_opt_ins", label: "WhatsApp opt-ins recorded" },
  { key: "enquiry_date_stated", label: "Enquiry date from the date you entered" },
  { key: "no_enquiry_date", label: "No enquiry date" },
  { key: "minors", label: "Flagged as minors (agent speaks to a parent)" },
  { key: "dnd_registered", label: "Registered on DND" },
  { key: "skipped_opted_out", label: "Skipped: opted out" },
];

export const ROLE_NAMES: Record<string, string> = {
  owner: "Owner",
  admin: "Admin",
  campaign_manager: "Campaign manager",
  counsellor: "Counsellor",
  reviewer: "Reviewer",
  viewer: "Viewer",
};

export const TASK_KINDS: Record<string, string> = {
  follow_up: "Call back",
  review: "Check a call",
  question: "Unanswered question",
  reply: "WhatsApp message",
};

/** What a counsellor should do for each kind of task, in one line. */
export const TASK_KIND_HELP: Record<string, string> = {
  follow_up: "This person is interested. Call them back.",
  review: "The agent may have said something wrong. Open the call, check it and correct it if needed.",
  question: "The agent could not answer this. Find the answer, then call or message them.",
  reply: "They need a person to answer on WhatsApp. Open their conversation and reply.",
};
