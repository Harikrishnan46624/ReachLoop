// One function per API route. Paths and bodies follow backend/src/reachloop/api/*routes.py.

import { request } from "./client";
import type {
  CallerId,
  CallerIdIn,
  DataAccessCatalogue,
  DataKey,
  DataKeyCreated,
  DataKeyIn,
  Call,
  CallFilters,
  CallPage,
  CampaignDetail,
  CampaignRun,
  CampaignSpec,
  CampaignSummary,
  CampaignVersion,
  CampaignContacts,
  ContactFilters,
  ContactImport,
  ContactJourney,
  Conversation,
  CounsellorMessageIn,
  JourneyPage,
  Credits,
  Eligibility,
  Fact,
  Funnel,
  InboundLine,
  KnowledgeDocument,
  KnowledgeSet,
  KnowledgeSetDetail,
  OptOutIn,
  OptOutOut,
  Outcome,
  Passage,
  PlatformCallerId,
  RetryQueued,
  ReviewIn,
  ReviewItem,
  Task,
  TaskStatus,
  TemplateDetail,
  TemplateStatus,
  TemplateSummary,
  TestCallOut,
  TestCallSetup,
  Transcript,
  UUID,
  VisitBooking,
  VisitSlot,
  VisitSlotIn,
  WhatsAppAccountIn,
  WhatsAppLibrary,
  WhatsAppNumber,
  WhatsAppProfile,
  WhatsAppTemplateRecord,
  WebhookDelivery,
  WebhookEndpoint,
  WebhookEndpointIn,
  WebhookEndpointWithSecret,
  WebhookTestResult,
  Workspace,
} from "./types";

const id = encodeURIComponent;
// Parsing and embedding a document, or drafting a fact sheet with the model, takes a while.
const SLOW = 180_000;

export const api = {
  health: () => request<{ status: string; version: string }>("/healthz"),

  // Templates
  templates: () => request<TemplateSummary[]>("/v1/templates"),
  template: (key: string) => request<TemplateDetail>(`/v1/templates/${id(key)}`),

  // Campaigns
  campaigns: () => request<CampaignSummary[]>("/v1/campaigns"),
  campaign: (campaignId: UUID) => request<CampaignDetail>(`/v1/campaigns/${id(campaignId)}`),
  createCampaign: (body: { name: string; template_key: string; template_version?: string | null }) =>
    request<CampaignDetail>("/v1/campaigns", { method: "POST", body }),
  updateDraft: (campaignId: UUID, revision: number, changes: Partial<CampaignSpec>) =>
    request<CampaignDetail>(`/v1/campaigns/${id(campaignId)}/draft`, {
      method: "PATCH",
      body: { revision, changes },
    }),
  publish: (campaignId: UUID, version: number) =>
    request<CampaignVersion>(`/v1/campaigns/${id(campaignId)}/versions/${version}/publish`, {
      method: "POST",
    }),
  campaignVersion: (campaignId: UUID, version: number) =>
    request<CampaignVersion>(`/v1/campaigns/${id(campaignId)}/versions/${version}`),
  eligibility: (campaignId: UUID) => request<Eligibility>(`/v1/campaigns/${id(campaignId)}/eligibility`),
  analytics: (campaignId: UUID) => request<Funnel>(`/v1/campaigns/${id(campaignId)}/analytics`),
  exportCsv: (campaignId: UUID) => request<string>(`/v1/campaigns/${id(campaignId)}/export.csv`, { text: true }),

  // Runs
  runs: (campaignId: UUID) => request<CampaignRun[]>(`/v1/campaigns/${id(campaignId)}/runs`),
  startRun: (campaignId: UUID) => request<CampaignRun>(`/v1/campaigns/${id(campaignId)}/runs`, { method: "POST" }),
  changeRun: (campaignId: UUID, action: "pause" | "resume" | "stop", reason?: string) =>
    request<CampaignRun>(`/v1/campaigns/${id(campaignId)}/runs/current/${action}`, {
      method: "POST",
      body: action === "pause" && reason ? { reason } : undefined,
    }),

  // Phone: test calls (development only) and the inbound line
  testCallSetup: () => request<TestCallSetup>("/v1/test-calls"),
  placeTestCall: (campaignId: UUID, phoneIndex: number, name?: string) =>
    request<TestCallOut>(`/v1/campaigns/${id(campaignId)}/test-calls`, {
      method: "POST",
      body: { phone_index: phoneIndex, name: name || null },
    }),
  inboundLine: () => request<InboundLine>("/v1/inbound-line"),
  answerInbound: (campaignId: UUID) =>
    request<InboundLine>("/v1/inbound-line", { method: "PUT", body: { campaign_id: campaignId } }),
  switchOffInbound: () => request<InboundLine>("/v1/inbound-line", { method: "DELETE" }),

  // Contact imports
  uploadImport: (campaignId: UUID, file: File) => {
    const form = new FormData();
    form.append("file", file);
    form.append("campaign_id", campaignId);
    return request<ContactImport>("/v1/contact-imports", { method: "POST", form, timeoutMs: SLOW });
  },
  contactImport: (importId: UUID) => request<ContactImport>(`/v1/contact-imports/${id(importId)}`),
  campaignImports: (campaignId: UUID) => request<CampaignContacts>(`/v1/campaigns/${id(campaignId)}/contact-imports`),
  commitImport: (
    importId: UUID,
    mapping: Record<string, string | null>,
    keepUnmapped: boolean,
    statedEnquiryDate: string | null = null,
  ) =>
    request<ContactImport>(`/v1/contact-imports/${id(importId)}/commit`, {
      method: "POST",
      body: { mapping, keep_unmapped_columns: keepUnmapped, stated_enquiry_date: statedEnquiryDate },
      timeoutMs: SLOW,
    }),

  // Workspace
  workspace: () => request<Workspace>("/v1/workspace"),
  updateWorkspace: (body: { a2p_declaration_ref: string | null }) =>
    request<Workspace>("/v1/workspace", { method: "PATCH", body }),
  callerIds: () => request<CallerId[]>("/v1/caller-ids"),
  registerCallerId: (body: CallerIdIn) => request<CallerId>("/v1/caller-ids", { method: "POST", body }),
  platformCallerId: () => request<PlatformCallerId>("/v1/platform-caller-id"),
  whatsappTemplates: () => request<WhatsAppTemplateRecord[]>("/v1/whatsapp-templates"),
  putWhatsappTemplate: (
    name: string,
    language: string,
    body: { category: "utility" | "marketing"; status: TemplateStatus; provider_template_id?: string | null },
  ) =>
    request<WhatsAppTemplateRecord>(`/v1/whatsapp-templates/${id(name)}/${id(language)}`, {
      method: "PUT",
      body,
    }),
  syncWhatsappTemplates: () =>
    request<{ added: number; updated: number; skipped: number }>("/v1/whatsapp-templates/sync", {
      method: "POST",
    }),
  whatsappNumber: () => request<WhatsAppNumber>("/v1/whatsapp-number"),
  connectWhatsappAccount: (body: WhatsAppAccountIn) =>
    request<WhatsAppNumber>("/v1/whatsapp-account", { method: "PUT", body }),
  disconnectWhatsappAccount: () => request<WhatsAppNumber>("/v1/whatsapp-account", { method: "DELETE" }),
  whatsappLibrary: () => request<WhatsAppLibrary>("/v1/whatsapp-library"),
  whatsappProfile: () => request<WhatsAppProfile>("/v1/whatsapp-profile"),
  putWhatsappProfile: (body: WhatsAppProfile) =>
    request<WhatsAppProfile>("/v1/whatsapp-profile", { method: "PUT", body }),
  optOut: (body: OptOutIn) => request<OptOutOut>("/v1/opt-outs", { method: "POST", body }),
  credits: (limit = 50) => request<Credits>("/v1/credits", { query: { limit } }),

  // People and their journeys. Reading a conversation or a journey is written to the audit log.
  contacts: (filters: ContactFilters) => request<JourneyPage>("/v1/contacts", { query: { ...filters } }),
  contact: (contactId: UUID) => request<ContactJourney>(`/v1/contacts/${id(contactId)}`),
  conversation: (contactId: UUID, limit = 200) =>
    request<Conversation>(`/v1/contacts/${id(contactId)}/conversation`, { query: { limit } }),
  setAssistant: (contactId: UUID, paused: boolean) =>
    request<Conversation>(`/v1/contacts/${id(contactId)}/assistant`, { method: "PUT", body: { paused } }),
  sendWhatsapp: (contactId: UUID, body: CounsellorMessageIn) =>
    request<Conversation>(`/v1/contacts/${id(contactId)}/whatsapp`, { method: "POST", body }),

  // Calls, review, tasks
  calls: (filters: CallFilters) => request<CallPage>("/v1/calls", { query: { ...filters } }),
  call: (attemptId: UUID) => request<Call>(`/v1/calls/${id(attemptId)}`),
  transcript: (attemptId: UUID) => request<Transcript>(`/v1/calls/${id(attemptId)}/transcript`),
  retryCall: (attemptId: UUID) => request<RetryQueued>(`/v1/calls/${id(attemptId)}/retry`, { method: "POST" }),
  reviewQueue: (limit = 50) => request<ReviewItem[]>("/v1/review-queue", { query: { limit } }),
  review: (outcomeId: UUID, body: ReviewIn) =>
    request<Outcome>(`/v1/outcomes/${id(outcomeId)}/review`, { method: "POST", body }),
  tasks: (status: TaskStatus, limit = 200) => request<Task[]>("/v1/tasks", { query: { status, limit } }),
  taskAction: (taskId: UUID, action: "acknowledge" | "complete") =>
    request<Task>(`/v1/tasks/${id(taskId)}/${action}`, { method: "POST" }),

  // Knowledge
  knowledgeSets: () => request<KnowledgeSet[]>("/v1/knowledge-sets"),
  knowledgeSet: (setId: UUID) => request<KnowledgeSetDetail>(`/v1/knowledge-sets/${id(setId)}`),
  createKnowledgeSet: (name: string) => request<KnowledgeSet>("/v1/knowledge-sets", { method: "POST", body: { name } }),
  uploadDocument: (setId: UUID, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<KnowledgeDocument>(`/v1/knowledge-sets/${id(setId)}/documents`, {
      method: "POST",
      form,
      timeoutMs: SLOW,
    });
  },
  deleteDocument: (setId: UUID, documentId: UUID) =>
    request<void>(`/v1/knowledge-sets/${id(setId)}/documents/${id(documentId)}`, { method: "DELETE" }),
  generateFactSheet: (setId: UUID, institutionName: string) =>
    request<KnowledgeSetDetail>(`/v1/knowledge-sets/${id(setId)}/fact-sheet/generate`, {
      method: "POST",
      body: { institution_name: institutionName },
      timeoutMs: SLOW * 2,
    }),
  updateFactSheet: (setId: UUID, facts: Fact[]) =>
    request<KnowledgeSetDetail>(`/v1/knowledge-sets/${id(setId)}/fact-sheet`, {
      method: "PUT",
      body: { facts },
    }),
  approveKnowledgeSet: (setId: UUID) =>
    request<KnowledgeSetDetail>(`/v1/knowledge-sets/${id(setId)}/approve`, { method: "POST" }),
  reviseKnowledgeSet: (setId: UUID) =>
    request<KnowledgeSet>(`/v1/knowledge-sets/${id(setId)}/revise`, { method: "POST" }),
  searchKnowledge: (setId: UUID, query: string) =>
    request<Passage[]>(`/v1/knowledge-sets/${id(setId)}/search`, { method: "POST", body: { query } }),

  // Visits
  visitSlots: (startsAfter?: string, limit = 500) =>
    request<VisitSlot[]>("/v1/visit-slots", { query: { starts_after: startsAfter, limit } }),
  createVisitSlot: (body: VisitSlotIn) => request<VisitSlot>("/v1/visit-slots", { method: "POST", body }),
  updateVisitSlot: (slotId: UUID, body: { status?: "open" | "closed"; capacity?: number }) =>
    request<VisitSlot>(`/v1/visit-slots/${id(slotId)}`, { method: "PATCH", body }),
  visitBookings: (campaignId?: UUID, limit = 500) =>
    request<VisitBooking[]>("/v1/visit-bookings", { query: { campaign_id: campaignId, limit } }),

  // Data sharing: data keys and webhooks (owners and admins)
  dataAccessCatalogue: () => request<DataAccessCatalogue>("/v1/data-access/catalogue"),
  dataKeys: () => request<DataKey[]>("/v1/data-keys"),
  createDataKey: (body: DataKeyIn) => request<DataKeyCreated>("/v1/data-keys", { method: "POST", body }),
  revokeDataKey: (keyId: UUID) => request<DataKey>(`/v1/data-keys/${id(keyId)}`, { method: "DELETE" }),
  webhookEndpoints: () => request<WebhookEndpoint[]>("/v1/webhook-endpoints"),
  createWebhookEndpoint: (body: WebhookEndpointIn) =>
    request<WebhookEndpointWithSecret>("/v1/webhook-endpoints", { method: "POST", body }),
  updateWebhookEndpoint: (endpointId: UUID, body: Partial<WebhookEndpointIn> & { enabled?: boolean }) =>
    request<WebhookEndpoint>(`/v1/webhook-endpoints/${id(endpointId)}`, { method: "PATCH", body }),
  rotateWebhookSecret: (endpointId: UUID) =>
    request<WebhookEndpointWithSecret>(`/v1/webhook-endpoints/${id(endpointId)}/rotate-secret`, { method: "POST" }),
  deleteWebhookEndpoint: (endpointId: UUID) =>
    request<void>(`/v1/webhook-endpoints/${id(endpointId)}`, { method: "DELETE" }),
  testWebhookEndpoint: (endpointId: UUID) =>
    request<WebhookTestResult>(`/v1/webhook-endpoints/${id(endpointId)}/test`, { method: "POST" }),
  webhookDeliveries: (endpointId: UUID) =>
    request<WebhookDelivery[]>(`/v1/webhook-endpoints/${id(endpointId)}/deliveries`, { query: { limit: 50 } }),
};
