// Types of the v1 API. They mirror backend/src/reachloop/api/schemas.py and mvp_schemas.py;
// change them together. Decimals arrive as strings and timestamps as ISO 8601 strings.

export type UUID = string;
export type Timestamp = string;
export type Money = string;

export type Role = "owner" | "admin" | "campaign_manager" | "counsellor" | "reviewer" | "viewer";

// --- Templates -----------------------------------------------------------------------------

export interface TemplateSummary {
  key: string;
  version: string;
  title: string;
  description: string;
}

export interface TemplateDetail extends TemplateSummary {
  spec: CampaignSpec;
}

// --- Campaign spec (domain/campaigns/spec.py) -----------------------------------------------

export type LanguageCode =
  "en-IN" | "hi-IN" | "ml-IN" | "ta-IN" | "te-IN" | "kn-IN" | "mr-IN" | "bn-IN" | "gu-IN" | "pa-IN" | "od-IN";

export type FieldType = "string" | "phone" | "date" | "integer" | "language" | "boolean";

export interface ContactField {
  key: string;
  label: string;
  type: FieldType;
  required: boolean;
  synonyms: string[];
  in_prompt: boolean;
}

export interface Audience {
  subject_minor_default: boolean;
  grade_field: string | null;
  dob_field: string | null;
  subject_name_field: string | null;
}

export interface Persona {
  name: string;
  default_language: LanguageCode;
  languages: LanguageCode[];
  voices: Partial<Record<LanguageCode, string>>;
}

export interface OutcomeLabel {
  key: string;
  label: string;
  description: string;
  signals: string[];
  sub_labels: string[];
}

export interface OutcomeRef {
  outcome: string;
  sub_label: string | null;
}

export interface OutcomeRule {
  when: OutcomeRef;
  require_any: string[];
  description: string;
}

export interface OutcomeSpec {
  labels: OutcomeLabel[];
  fields_schema: Record<string, unknown>;
  next_actions: string[];
  confidence_threshold: number;
  summary_max_chars: number;
  rules: OutcomeRule[];
}

/** A test on one field the analyser took from the call; exactly one of the three tests is set. */
export interface FieldCondition {
  field: string;
  is_set: boolean | null;
  equals: boolean | number | string | null;
  includes: string | null;
}

export interface PlaybookStep {
  action: string;
  template: string | null;
  anchor: "outcome" | "visit_slot";
  offset_minutes: number;
  task_due_minutes: number | null;
  only_if: FieldCondition[];
  /** A recall or WhatsApp step skipped when the person replied, booked or called since it was planned. */
  skip_if_engaged?: boolean;
}

export interface PlaybookRule {
  when: OutcomeRef;
  steps: PlaybookStep[];
}

export interface SpecWhatsAppTemplate {
  name: string;
  category: "utility" | "marketing";
  language: LanguageCode;
  purpose: string;
}

export interface TimeBand {
  key: string;
  start: string;
  end: string;
}

export type Weekday = "mon" | "tue" | "wed" | "thu" | "fri" | "sat" | "sun";

export interface CallingRules {
  window_start: string;
  window_end: string;
  days: Weekday[];
  bands: TimeBand[];
  max_attempts: number;
  max_concurrent_calls: number;
  soft_wrap_seconds: number;
  hard_stop_seconds: number;
  /** Hours a contact rests after another campaign of the workspace dialled them. */
  cross_campaign_gap_hours?: number;
  /** Unanswered dials in a row, across campaigns, after which the number is left alone. */
  give_up_after_unanswered?: number;
}

export type FirstTouchMode = "call_if_no_reply" | "call_only_if_asked";

/** Open on WhatsApp before any call: a reply saves the call. */
export interface FirstTouch {
  template: string;
  mode: FirstTouchMode;
  wait_minutes: number;
}

export interface Variant {
  key: string;
  label: string;
  weight: number;
  opening?: Partial<Record<LanguageCode, string>>;
  opening_without_contact_name?: Partial<Record<LanguageCode, string>>;
  script_note?: string | null;
}

/** An A/B test of the campaign's opening line or offer. */
export interface Experiment {
  name: string;
  variants: Variant[];
}

export interface CampaignSpec {
  campaign_type: "promotional" | "service";
  sector: string;
  institution_name: string;
  contact_fields: ContactField[];
  audience: Audience;
  goal: { description: string; success_definition: string };
  persona: Persona;
  disclosure: {
    opening: Partial<Record<LanguageCode, string>>;
    /** Spoken instead of `opening` when the contact list gave no name; never uses {contact_name}. */
    opening_without_contact_name?: Partial<Record<LanguageCode, string>>;
  };
  script: { questions: string[]; guardrails: string[] };
  knowledge: { knowledge_set_id: UUID | null; max_pack_tokens: number };
  tools: string[];
  outcome: OutcomeSpec;
  playbook: PlaybookRule[];
  whatsapp_templates: SpecWhatsAppTemplate[];
  calling: CallingRules;
  caller_id_ids: UUID[];
  first_touch?: FirstTouch | null;
  experiment?: Experiment | null;
}

// --- Campaigns -----------------------------------------------------------------------------

export type CampaignStatus = "draft" | "published" | "running" | "paused" | "completed" | "archived";

export interface CampaignSummary {
  id: UUID;
  name: string;
  campaign_type: string;
  template_key: string;
  template_version: string;
  status: CampaignStatus;
  draft_revision: number;
  current_version: number | null;
  created_at: Timestamp;
  updated_at: Timestamp;
}

export interface CampaignDetail extends CampaignSummary {
  draft_spec: CampaignSpec;
}

export interface CampaignVersion {
  id: UUID;
  campaign_id: UUID;
  version: number;
  spec: CampaignSpec;
  spec_sha256: string;
  template_key: string;
  template_version: string;
  published_by: string;
  published_at: Timestamp;
}

export interface Eligibility {
  campaign_id: UUID;
  spec_source: string;
  evaluated_at: Timestamp;
  open_contacts: number;
  callable_now: number;
  permanently_blocked: number;
  waiting: number;
  blocks: Record<string, number>;
}

export interface CampaignRun {
  id: UUID;
  campaign_id: UUID;
  campaign_version_id: UUID;
  status: "running" | "paused" | "completed" | "stopped";
  started_by: string;
  started_at: Timestamp;
  paused_at: Timestamp | null;
  pause_reason: string | null;
  completed_at: Timestamp | null;
}

export interface Funnel {
  campaign_id: UUID;
  contacts: { total: number } & Record<string, number>;
  calls: {
    attempts: number;
    contacts_reached: number;
    reach_rate: number | null;
    connected_minutes: number;
    system_outcomes: Record<string, number>;
  };
  outcomes: Record<string, number>;
  visits: {
    booked: number;
    visitors: number;
    attended: number;
    no_show: number;
    confirmed: number;
    /** Visits more than a day past whose attendance nobody marked. */
    unmarked: number;
  };
  /** Families credited to this campaign at each stage; a later stage counts the earlier ones too. */
  admissions: {
    applied: number;
    fee_paid: number;
    joined: number;
    lost: number;
    lost_by_reason: Record<string, number>;
  };
  completeness: {
    /** Share of past visits whose attendance is marked; null before any visit is due. */
    attendance: number | null;
    /** Share of families who came to a visit with any admission stage recorded. */
    admissions: number | null;
    /** Below this, a cost per stage rests on too little data to trust. */
    trusted_from: number;
  };
  whatsapp: { messages: number; by_status: Record<string, number> };
  spend_inr: {
    calls: Money;
    whatsapp: Money;
    total: Money;
    per_visit_booked: Money | null;
    per_visit_attended: Money | null;
    per_application: Money | null;
    per_fee_paid: Money | null;
    per_enrolment: Money | null;
  };
  /** Each family counted once at its furthest step, so every step is nested in the one before. */
  stages: FamilyFunnel;
  returns: Returns;
  /** The last eight weeks, oldest first, ending with this week. */
  weekly: WeekResult[];
  savings: {
    first_touch_messages: number;
    replied_on_whatsapp_no_call: number;
    whatsapp_only_no_call: number;
    dead_numbers_stopped: number;
    never_answering_stopped: number;
    voicemail_calls_not_charged: number;
    voicemail_minutes_not_charged: number;
  };
  experiment: ExperimentResult | null;
}

export type FunnelStepKey =
  "listed" | "worked" | "talked" | "interested" | "visit_booked" | "visited" | "applied" | "fee_paid" | "joined";

export interface FunnelStep {
  key: FunnelStepKey;
  /** Families that reached this step or went further. */
  count: number;
  /** What the rate is out of: the step before, or for "visited" the visits that have happened. */
  base: number | null;
  rate: number | null;
  /** Families that reached this step and went no further. */
  stuck: number;
  /** Who is stuck here, by where they stopped; each opens as a list on the People page. */
  groups: { key: FunnelGroup; count: number }[];
  cost_per_family_inr: Money | null;
  /** False when the rate rests on attendance or admission records too incomplete to read as a loss. */
  trusted: boolean;
  hot?: number;
  hot_no_visit?: number;
}

/** Where a family stopped in a campaign's funnel; the People page lists a group's families. */
export type FunnelGroup =
  | "not_tried"
  | "not_reached"
  | "no_interest"
  | "interested_no_visit"
  | "hot_no_visit"
  | "visit_upcoming"
  | "missed_visit"
  | "visit_unmarked"
  | "visit_tomorrow_unconfirmed"
  | "came_no_application"
  | "applied_no_fee"
  | "paid_not_joined"
  | "joined";

export interface WeekResult {
  /** The Monday the week starts on (IST). */
  week_start: string;
  talked: number;
  visits_booked: number;
  visited: number;
  joined: number;
  spend_inr: Money;
  per_visit_booked_inr: Money | null;
}

export interface Returns {
  /** From the workspace's growth settings; null until someone sets it. */
  average_fee_inr: Money | null;
  joined: number;
  fee_value_inr: Money | null;
  /** Fee value over spend, e.g. 17.0 for 17 times; null with no spend or no fee. */
  return_multiple: number | null;
  baseline_cost_per_admission_inr: Money | null;
  /** What the same admissions would have cost at the old cost per admission, less the spend. */
  saved_vs_baseline_inr: Money | null;
  /** False when too few admission stages are recorded: the families who joined are undercounted. */
  trusted: boolean;
}

export interface FamilyFunnel {
  steps: FunnelStep[];
  /** The step with the lowest rate, on enough families and trusted records; null if none qualifies. */
  biggest_drop: FunnelStepKey | null;
  min_base_for_drop: number;
  /** The groups a counsellor should work first, in order; empty ones are left out. */
  next_actions: { key: FunnelGroup; count: number }[];
}

export interface ExperimentResult {
  name: string;
  variants: {
    key: string;
    label: string;
    contacts: number;
    reached: number;
    visits_booked: number;
    booking_rate: number | null;
  }[];
  leader: string | null;
  p_value: number | null;
  significant: boolean;
  enough_data: boolean;
  min_reached_per_variant: number;
}

// --- Contact imports -----------------------------------------------------------------------

export interface ImportField {
  key: string;
  label: string;
  type: string;
  required: boolean;
}

export interface ImportIssue {
  row: number;
  field: string | null;
  code: string;
  message: string;
  severity: "error" | "duplicate" | "warning";
}

export interface ImportReport {
  rows: number;
  rejected: number;
  duplicates_in_file: number;
  enquiries_older_than_7_days: number;
  issues: ImportIssue[];
  issues_truncated: boolean;
  [count: string]: number | boolean | ImportIssue[];
}

export interface ContactImport {
  id: UUID;
  campaign_id: UUID;
  filename: string;
  status: "uploaded" | "committed";
  row_count: number;
  headers: string[];
  suggested_mapping: Record<string, string | null>;
  mapping: Record<string, string | null> | null;
  report: ImportReport | null;
  created_at: Timestamp;
  committed_at: Timestamp | null;
  fields: ImportField[] | null;
}

/** One upload in a campaign's list, without its mapping or row problems. */
export interface ContactImportSummary {
  id: UUID;
  filename: string;
  status: "uploaded" | "committed";
  row_count: number;
  created_at: Timestamp;
  committed_at: Timestamp | null;
  added_to_campaign: number | null;
  rejected: number | null;
}

export interface CampaignContacts {
  /** Contacts in the campaign, from every upload together. */
  total_contacts: number;
  /** Newest first. */
  imports: ContactImportSummary[];
}

// --- Workspace -----------------------------------------------------------------------------

export interface Workspace {
  id: UUID;
  name: string;
  plan: string;
  regulated_entity: boolean;
  a2p_declaration_ref: string | null;
}

export interface CallerId {
  id: UUID;
  number_e164: string;
  series: "140" | "1600";
  trunk_ref: string | null;
  declaration_ref: string | null;
  declared_at: Timestamp | null;
  status: "active" | "suspended";
  created_at: Timestamp;
}

export interface CallerIdIn {
  number: string;
  series: "140" | "1600";
  trunk_ref?: string | null;
  declaration_ref?: string | null;
  declared_at?: Timestamp | null;
}

/** ReachLoop's calling number. A campaign that attaches no caller ID of its own calls from it. */
export interface PlatformCallerId {
  /** Null while ReachLoop has no calling number set up. */
  number_e164: string | null;
  /** Null for a number in neither the 140 nor the 1600 series. */
  series: "140" | "1600" | null;
  declared: boolean;
  /** True: the number calls for every campaign type whatever its series. */
  any_series: boolean;
  /** False while ReachLoop has no outbound trunk to call on. */
  trunks_configured: boolean;
}

/** Development only: whether the console can ring a team phone with a campaign's agent. */
export interface TestCallSetup {
  available: boolean;
  /** Why test calls are not available, when they are not. */
  reason: string | null;
  from_number: string | null;
  /** The team's phones (REACHLOOP_TEST_CALL_NUMBERS), masked, picked by index. */
  phones: { index: number; masked: string }[];
}

export interface TestCallOut {
  attempt_id: UUID;
  test_campaign_id: UUID;
  version: number;
  to_masked: string;
}

/** The number people call, and which of the workspace's campaigns answers it. */
export interface InboundLine {
  /** Null while ReachLoop has no phone number. */
  number_e164: string | null;
  calling_configured: boolean;
  /** Another workspace answers this number. */
  held_elsewhere: boolean;
  enabled: boolean;
  source_campaign_id: UUID | null;
  source_campaign_name: string | null;
  /** The archived "[inbound]" copy the calls are recorded on. */
  answer_campaign_id: UUID | null;
  version: number | null;
  enabled_by: string | null;
  updated_at: string | null;
}

export type TemplateStatus = "pending" | "approved" | "rejected" | "paused";

export interface WhatsAppTemplateRecord {
  id: UUID;
  name: string;
  language: string;
  category: "utility" | "marketing";
  status: TemplateStatus;
  provider_template_id: string | null;
  updated_at: Timestamp;
}

/** A WhatsApp Business number the workspace connected, to send from instead of ReachLoop's. */
export interface WhatsAppAccount {
  id: UUID;
  phone_number_id: string;
  waba_id: string;
  display_number: string;
  status: "active" | "disconnected";
  updated_at: Timestamp;
}

export interface WhatsAppAccountIn {
  phone_number_id: string;
  waba_id: string;
  display_number: string;
  access_token: string;
}

/** The number follow-ups go out from: the workspace's own, if it connected one, or ReachLoop's. */
export interface WhatsAppNumber {
  source: "own" | "platform";
  /** The number in use. */
  display_number: string | null;
  /** False while the platform records messages instead of sending them. */
  sending: boolean;
  /** Webhooks are set up, so replies and STOP reach the workspace. */
  receiving_replies: boolean;
  /** ReachLoop's number, which the workspace uses when it has none of its own. */
  platform_display_number: string | null;
  own_account: WhatsAppAccount | null;
}

/** A quick-reply button on a ready-made template, and what the conversation does when it is tapped. */
export interface LibraryButton {
  text: string;
  action: string;
  does: string;
}

/** A ready-made WhatsApp template, previewed in this workspace's name. */
export interface LibraryTemplate {
  name: string;
  category: "utility" | "marketing";
  language: string;
  purpose: string;
  header: string | null;
  body: string;
  footer: string | null;
  /** The body with sample values and this workspace's name filled in. */
  preview: string;
  variables: string[];
  buttons: LibraryButton[];
  /** null: not recorded for this workspace yet. */
  status: TemplateStatus | null;
}

export interface WhatsAppLibrary {
  templates: LibraryTemplate[];
  flows: { name: string; purpose: string }[];
  /** Flows open in replies once ReachLoop has published them. */
  flows_enabled: boolean;
}

export interface WhatsAppCampus {
  name: string | null;
  address: string | null;
  latitude: number | null;
  longitude: number | null;
}

/** What WhatsApp replies can share: the website, the brochure and the campus location. */
export interface WhatsAppProfile {
  website_url: string | null;
  brochure_url: string | null;
  campus: WhatsAppCampus;
  /** More documents counsellors can send by hand from a person's journey. */
  documents?: SharedDocument[];
}

export interface SharedDocument {
  name: string;
  url: string;
}

export interface OptOutIn {
  phone: string;
  source: "call" | "whatsapp" | "sms" | "email" | "api";
  reason?: string | null;
}

export interface OptOutOut {
  id: UUID;
  source: string;
  created_at: Timestamp;
  created: boolean;
}

// --- Calls, outcomes, review, tasks --------------------------------------------------------

export interface Outcome {
  id: UUID;
  call_attempt_id: UUID;
  label: string;
  sub_label: string;
  confidence: number;
  language: string | null;
  fields: Record<string, unknown>;
  summary: string;
  next_action: string;
  validation_status: "valid" | "needs_review" | "reviewed";
  model_id: string;
  prompt_version: string;
  analysis: Record<string, unknown>;
  review_label: string | null;
  review: Record<string, unknown> | null;
  reviewed_by: string | null;
  reviewed_at: Timestamp | null;
  actioned_at: Timestamp | null;
  created_at: Timestamp;
}

export interface Call {
  id: UUID;
  campaign_id: UUID;
  campaign_version_id: UUID;
  contact_id: UUID;
  attempt_no: number;
  band: string | null;
  system_outcome: string | null;
  sip_status: number | null;
  amd_result: string | null;
  started_at: Timestamp | null;
  answered_at: Timestamp | null;
  ended_at: Timestamp | null;
  duration_seconds: number | null;
  has_transcript: boolean;
  outcome: Outcome | null;
}

export interface TranscriptTurn {
  speaker: "agent" | "caller";
  text: string;
  language: string | null;
  started_at: Timestamp | null;
  ended_at: Timestamp | null;
  interrupted: boolean;
}

export interface TranscriptToolCall {
  name: string;
  arguments: Record<string, unknown>;
  ok: boolean;
  result: Record<string, unknown> | null;
  error: string | null;
  at: Timestamp | null;
}

export interface Transcript {
  schema_version: number;
  call_attempt_id: UUID;
  started_at: Timestamp;
  ended_at: Timestamp;
  opening_language: string;
  end_reason: string | null;
  turns: TranscriptTurn[];
  tool_calls: TranscriptToolCall[];
}

// --- People, journeys and conversations -----------------------------------------------------

/** The furthest step a contact has reached in a campaign. */
export type JourneyStage = "new" | "called" | "reached" | "messaged" | "replied" | "visit_booked";
export type LeadTier = "hot" | "warm" | "cold";
export type AdmissionStage = "applied" | "fee_paid" | "joined" | "lost";

/** One contact in one campaign, and how far they have come. */
export interface JourneyRow {
  contact_id: UUID;
  name: string | null;
  phone_masked: string;
  language: string | null;
  enquiry_at: Timestamp | null;
  enquiry_source: string | null;
  /** The campaign fields beyond the core ones (student name, course, …), as imported. */
  fields: Record<string, unknown>;
  opted_out: boolean;
  lead_score: number | null;
  lead_tier: LeadTier | null;
  admission_stage: AdmissionStage | null;
  counsellor_id: UUID | null;
  counsellor_name: string | null;
  campaign_id: UUID;
  campaign_name: string;
  status: "pending" | "in_progress" | "done" | "stopped";
  final_outcome: string | null;
  callback_at: Timestamp | null;
  added_at: Timestamp;
  calls: number;
  reached: boolean;
  last_call_at: Timestamp | null;
  latest_outcome: string | null;
  latest_outcome_status: Outcome["validation_status"] | null;
  messages: number;
  failed_messages: number;
  replied: boolean;
  visit_at: Timestamp | null;
  open_tasks: number;
  stage: JourneyStage;
  last_activity_at: Timestamp;
  /** Their own calls to the line or WhatsApp messages reached a heavy-use limit. */
  heavy_use: boolean;
}

export interface JourneyPage {
  items: JourneyRow[];
  total: number;
  stage_counts: Record<JourneyStage, number>;
  /** Rows marked heavy use, under the campaign and search filters only. */
  heavy_use_count: number;
}

export interface ContactInfo {
  id: UUID;
  name: string | null;
  phone_masked: string;
  language: string | null;
  subject_is_minor: boolean;
  enquiry_at: Timestamp | null;
  enquiry_source: string | null;
  fields: Record<string, unknown>;
  opted_out_at: Timestamp | null;
  invalid_reason: string | null;
  created_at: Timestamp;
  lead_score: number | null;
  lead_tier: LeadTier | null;
  lead_score_reasons: { points: number; reason: string }[];
  lead_scored_at: Timestamp | null;
  admission_stage: AdmissionStage | null;
  /** YYYY-MM-DD */
  admission_stage_on: string | null;
  counsellor_id: UUID | null;
  counsellor_name: string | null;
}

export interface OutcomeBrief {
  id: UUID;
  label: string;
  sub_label: string;
  summary: string;
  next_action: string;
  validation_status: Outcome["validation_status"];
  confidence: number;
}

export interface JourneyCall {
  id: UUID;
  campaign_id: UUID;
  direction: "outbound" | "inbound";
  attempt_no: number;
  band: string | null;
  system_outcome: string | null;
  started_at: Timestamp;
  answered_at: Timestamp | null;
  ended_at: Timestamp | null;
  duration_seconds: number | null;
  /** What the workspace was charged: null until the call ends, unanswered calls are free. */
  cost_inr: Money | null;
  has_transcript: boolean;
  turn_count: number | null;
  opening_language: string | null;
  outcome: OutcomeBrief | null;
}

export type MessageStatus = "queued" | "sent" | "delivered" | "read" | "replied" | "failed";

export interface JourneyMessage {
  id: UUID;
  campaign_id: UUID | null;
  kind: "template" | "session";
  template_name: string;
  language: string | null;
  status: MessageStatus;
  error: string | null;
  /** What the workspace was charged; replies inside the service window are free. */
  cost_inr: Money | null;
  created_at: Timestamp;
  sent_at: Timestamp | null;
  delivered_at: Timestamp | null;
  read_at: Timestamp | null;
  replied_at: Timestamp | null;
}

/** What the workspace was charged for one person, across all their campaigns. */
export interface JourneyCosts {
  total_inr: Money;
  calls_inr: Money;
  whatsapp_inr: Money;
  calls: number;
  calls_charged: number;
  connected_seconds: number;
  messages: number;
  messages_charged: number;
}

export interface JourneyTask {
  id: UUID;
  campaign_id: UUID | null;
  kind: Task["kind"];
  reason: string;
  status: TaskStatus;
  due_at: Timestamp;
  created_at: Timestamp;
  completed_at: Timestamp | null;
  completed_by: string | null;
}

export interface JourneyVisit {
  id: UUID;
  campaign_id: UUID | null;
  call_attempt_id: UUID | null;
  label: string;
  starts_at: Timestamp;
  visitors: number;
  status: VisitStatus;
  created_at: Timestamp;
  confirmed_at: Timestamp | null;
  attendance_marked_at: Timestamp | null;
  actual_visitors: number | null;
  feedback: "great" | "okay" | "poor" | null;
}

/** Everything that happened to one contact: facts only, no message text. */
export type UsageMeasure = "calls_in" | "call_minutes" | "messages";

/** What a person started in one window: calls to the line and WhatsApp messages they wrote. */
export interface UsageWindow {
  hours: number;
  calls_in: number;
  call_seconds: number;
  messages: number;
  over: UsageMeasure[];
  limits: { calls_in: number; call_minutes: number; messages: number };
}

export interface HeavyUse {
  heavy: boolean;
  last_24h: UsageWindow;
  last_7d: UsageWindow;
}

export interface ContactJourney {
  contact: ContactInfo;
  costs: JourneyCosts;
  usage: HeavyUse;
  journeys: JourneyRow[];
  calls: JourneyCall[];
  messages: JourneyMessage[];
  tasks: JourneyTask[];
  visits: JourneyVisit[];
}

export interface ConversationTurn {
  at: Timestamp;
  channel: "whatsapp" | "call";
  speaker: "person" | "assistant" | "agent" | "counsellor" | "system";
  /** text, tap, form, reply, template or call */
  kind: string;
  text: string;
  call_attempt_id: UUID | null;
  message_id: UUID | null;
  message_status: MessageStatus | null;
}

/** The WhatsApp assistant's notes on a contact. A model wrote them, so they may be wrong. */
export interface AssistantNotes {
  summary: string;
  facts: { name: string; value: string }[];
  asked_about: string[];
  open_items: { item: string; owner: "whatsapp" | "call" | "counsellor" }[];
  next_step: string;
}

/** A document the person was sent on WhatsApp. The assistant and the voice agent are told about it. */
export interface SentDocument {
  at: Timestamp;
  name: string;
  by: "assistant" | "counsellor";
}

/** A counsellor's own WhatsApp message: text, a document from the library, or both. */
export interface CounsellorMessageIn {
  text?: string | null;
  /** "brochure", or "doc:<name>" for a document in the WhatsApp details. */
  document?: string | null;
  /** A new id per message written: sending the same one twice sends it once. */
  client_ref: UUID;
  /** Mark the person's open reply tasks done. */
  done_tasks?: boolean;
}

export interface Conversation {
  contact_id: UUID;
  assistant_paused: boolean;
  assistant_paused_at: Timestamp | null;
  assistant_paused_by: string | null;
  whatsapp_window_open: boolean;
  last_inbound_at: Timestamp | null;
  memory: AssistantNotes;
  memory_version: number;
  documents_sent: SentDocument[];
  turns: ConversationTurn[];
}

/** A call attempt in the list of every call. */
export interface CallRow {
  id: UUID;
  campaign_id: UUID;
  campaign_name: string;
  contact_id: UUID;
  contact_name: string | null;
  phone_masked: string;
  direction: "outbound" | "inbound";
  attempt_no: number;
  band: string | null;
  system_outcome: string | null;
  started_at: Timestamp;
  answered_at: Timestamp | null;
  duration_seconds: number | null;
  has_transcript: boolean;
  turn_count: number | null;
  opening_language: string | null;
  outcome_id: UUID | null;
  outcome_label: string | null;
  outcome_sub_label: string | null;
  outcome_summary: string | null;
  outcome_status: Outcome["validation_status"] | null;
  /** The latest call to the person in its campaign, not answered, and they may be called again. */
  can_retry: boolean;
  /** A retry was asked for after this call and has not been placed yet. */
  retry_queued: boolean;
}

/** A retry asked for from the Calls page: the person is next in the campaign's queue. */
export interface RetryQueued {
  call_id: UUID;
  campaign_id: UUID;
  contact_id: UUID;
  queued_at: Timestamp;
  /** The dialler calls only while the campaign runs; otherwise the call waits for its next run. */
  campaign_running: boolean;
}

export interface CallPage {
  items: CallRow[];
  total: number;
}

export interface ContactFilters {
  campaign_id?: UUID;
  stage?: JourneyStage;
  lead_tier?: LeadTier;
  /** An admission stage, or "none" for families with no stage recorded. */
  admission_stage?: AdmissionStage | "none";
  counsellor_id?: UUID;
  /** Where the family stopped in the campaign's funnel; needs campaign_id. */
  funnel_group?: FunnelGroup;
  heavy_use?: boolean;
  q?: string;
  limit?: number;
  offset?: number;
}

export interface CallFilters {
  campaign_id?: UUID;
  contact_id?: UUID;
  result?: string;
  direction?: "outbound" | "inbound";
  with_transcript?: boolean;
  q?: string;
  limit?: number;
  offset?: number;
}

export interface ReviewItem {
  outcome: Outcome;
  campaign_id: UUID;
  contact_id: UUID;
  attempt_no: number;
}

export interface ReviewIn {
  outcome: string;
  sub_label: string;
  next_action: string;
  fields?: Record<string, unknown> | null;
  summary?: string | null;
  language?: string | null;
  note?: string | null;
}

export type TaskStatus = "open" | "acknowledged" | "done" | "cancelled";

export interface Task {
  id: UUID;
  contact_id: UUID;
  contact_name: string | null;
  contact_phone_masked: string | null;
  campaign_id: UUID | null;
  outcome_id: UUID | null;
  counsellor_id: UUID | null;
  kind: "follow_up" | "review" | "question" | "reply";
  reason: string;
  status: TaskStatus;
  due_at: Timestamp;
  acknowledged_at: Timestamp | null;
  acknowledged_by: string | null;
  completed_at: Timestamp | null;
  completed_by: string | null;
  created_at: Timestamp;
}

// --- Knowledge -----------------------------------------------------------------------------

export const FACT_CATEGORIES = [
  "fees",
  "payment",
  "admissions",
  "deadlines",
  "programmes",
  "transport",
  "scholarships",
  "facilities",
  "timings",
  "contacts",
  "other",
] as const;

export type FactCategory = (typeof FACT_CATEGORIES)[number];

export interface Fact {
  category: FactCategory;
  topic: string;
  statement: string;
  source_chunk_id?: UUID | null;
  source?: string | null;
}

export interface FactSheet {
  facts: Fact[];
  generated?: {
    prompt?: string;
    model?: string;
    dropped?: unknown[];
    input_tokens?: number;
    output_tokens?: number;
    cost_inr?: Money;
  } | null;
  edited_by?: string;
}

export interface KnowledgeDocument {
  id: UUID;
  filename: string;
  content_type: string | null;
  size_bytes: number | null;
  chunk_count: number;
  created_at: Timestamp;
}

export interface KnowledgeSet {
  id: UUID;
  name: string;
  version: number;
  status: "draft" | "approved" | "retired";
  embedding_model: string | null;
  approved_by: string | null;
  approved_at: Timestamp | null;
  created_at: Timestamp;
}

export interface KnowledgeSetDetail extends KnowledgeSet {
  fact_sheet: FactSheet | null;
  documents: KnowledgeDocument[];
}

export interface Passage {
  chunk_id: UUID;
  document: string;
  section: string | null;
  content: string;
  score: number;
}

// --- Visits --------------------------------------------------------------------------------

export interface VisitSlot {
  id: UUID;
  campaign_id: UUID | null;
  label: string;
  starts_at: Timestamp;
  ends_at: Timestamp;
  capacity: number;
  booked: number;
  status: "open" | "closed";
}

export interface VisitSlotIn {
  campaign_id?: UUID | null;
  label: string;
  starts_at: string;
  ends_at: string;
  capacity: number;
}

export type VisitStatus = "booked" | "cancelled" | "attended" | "no_show";

export interface VisitBooking {
  id: UUID;
  slot_id: UUID;
  contact_id: UUID;
  campaign_id: UUID | null;
  call_attempt_id: UUID | null;
  visitors: number;
  status: VisitStatus;
  created_at: Timestamp;
  slot_label?: string | null;
  starts_at?: Timestamp | null;
  ends_at?: Timestamp | null;
  contact_name?: string | null;
  phone_masked?: string | null;
  confirmed_at?: Timestamp | null;
  attendance_marked_at?: Timestamp | null;
  attendance_marked_by?: string | null;
  attendance_marked_via?: string | null;
  actual_visitors?: number | null;
  feedback?: string | null;
}

// --- Credits -------------------------------------------------------------------------------

export interface CreditEntry {
  delta_inr: Money;
  reason: string;
  ref: string | null;
  created_at: Timestamp;
}

export interface Credits {
  balance_inr: Money;
  voice_rate_inr_per_minute: Money;
  recent: CreditEntry[];
}

// --- Data sharing (data keys and webhooks) ----------------------------------------------------

export interface ScopeInfo {
  scope: string;
  description: string;
  sensitive: boolean;
  /** The base scope a sensitive scope needs alongside it. */
  needs: string | null;
}

export interface EventTypeInfo {
  type: string;
  scope: string;
  description: string;
}

export interface DataAccessCatalogue {
  scopes: ScopeInfo[];
  event_types: EventTypeInfo[];
  max_key_days: number;
  data_api_url: string;
}

export interface DataKey {
  id: UUID;
  name: string;
  purpose: string;
  prefix: string;
  scopes: string[];
  sensitive: boolean;
  allowed_cidrs: string[];
  status: "active" | "expired" | "revoked";
  expires_at: Timestamp;
  last_used_at: Timestamp | null;
  created_by: string | null;
  created_at: Timestamp;
  revoked_at: Timestamp | null;
}

/** Returned once, at creation: the only time the full key is shown. */
export interface DataKeyCreated extends DataKey {
  key: string;
}

export interface DataKeyIn {
  name: string;
  purpose: string;
  scopes: string[];
  expires_in_days: number;
  allowed_cidrs: string[];
}

export interface WebhookEndpoint {
  id: UUID;
  url: string;
  description: string | null;
  event_types: string[];
  status: "active" | "disabled";
  disabled_reason: string | null;
  consecutive_failures: number;
  last_success_at: Timestamp | null;
  last_failure_at: Timestamp | null;
  secret_rotating_until: Timestamp | null;
  created_by: string;
  created_at: Timestamp;
}

/** Returned at creation and on rotation: the only times the signing secret is shown. */
export interface WebhookEndpointWithSecret extends WebhookEndpoint {
  secret: string;
}

export interface WebhookEndpointIn {
  url: string;
  description?: string | null;
  event_types: string[];
}

export interface WebhookDelivery {
  id: UUID;
  event_id: string;
  event_type: string;
  status: "pending" | "delivering" | "delivered" | "failed" | "cancelled";
  attempts: number;
  last_status_code: number | null;
  last_error: string | null;
  next_attempt_at: Timestamp | null;
  delivered_at: Timestamp | null;
  created_at: Timestamp;
}

export interface WebhookTestResult {
  ok: boolean;
  status_code: number | null;
  error: string | null;
  duration_ms: number;
}
