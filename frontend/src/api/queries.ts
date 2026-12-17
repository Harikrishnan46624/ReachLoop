// Query keys and read hooks. Mutations live next to the forms that use them and invalidate
// these keys, so every screen showing the same data refreshes together.

import { keepPreviousData, QueryClient, useQuery } from "@tanstack/react-query";
import { ApiError } from "./client";
import { api } from "./endpoints";
import type { CallFilters, CampaignDetail, ContactFilters, TaskStatus, UUID } from "./types";

/**
 * How many rows each list asks for. The API has no paging yet, so a screen whose list comes back
 * this long says it may not be everything (see ListLimitNotice).
 */
export const LIST_LIMITS = {
  reviewQueue: 200,
  tasks: 200,
  visitSlots: 500,
  visitBookings: 500,
  creditEntries: 50,
} as const;

export const keys = {
  workspace: ["workspace"] as const,
  templates: ["templates"] as const,
  template: (key: string) => ["templates", key] as const,
  campaigns: ["campaigns"] as const,
  campaign: (id: UUID) => ["campaigns", id] as const,
  campaignVersion: (id: UUID, version: number) => ["campaigns", id, "versions", version] as const,
  eligibility: (id: UUID) => ["campaigns", id, "eligibility"] as const,
  analytics: (id: UUID) => ["campaigns", id, "analytics"] as const,
  runs: (id: UUID) => ["campaigns", id, "runs"] as const,
  contactImport: (id: UUID) => ["contact-imports", id] as const,
  campaignImports: (campaignId: UUID) => ["campaigns", campaignId, "contact-imports"] as const,
  callerIds: ["caller-ids"] as const,
  platformCallerId: ["platform-caller-id"] as const,
  whatsappTemplates: ["whatsapp-templates"] as const,
  // Under whatsappTemplates, so a sync or a status change refreshes the library's statuses too.
  whatsappLibrary: ["whatsapp-templates", "library"] as const,
  whatsappProfile: ["whatsapp-profile"] as const,
  whatsappNumber: ["whatsapp-number"] as const,
  credits: ["credits"] as const,
  testCalls: ["test-calls"] as const,
  inboundLine: ["inbound-line"] as const,
  reviewQueue: ["review-queue"] as const,
  tasks: (status: TaskStatus) => ["tasks", status] as const,
  allTasks: ["tasks"] as const,
  call: (id: UUID) => ["calls", id] as const,
  calls: (filters: CallFilters) => ["calls", "list", filters] as const,
  contacts: (filters: ContactFilters) => ["contacts", "list", filters] as const,
  contactLists: ["contacts", "list"] as const,
  contact: (id: UUID) => ["contacts", id] as const,
  conversation: (id: UUID) => ["contacts", id, "conversation"] as const,
  dataAccessCatalogue: ["data-access", "catalogue"] as const,
  dataKeys: ["data-access", "keys"] as const,
  webhookEndpoints: ["data-access", "webhooks"] as const,
  webhookDeliveries: (id: UUID) => ["data-access", "webhooks", id, "deliveries"] as const,
  knowledgeSets: ["knowledge-sets"] as const,
  knowledgeSet: (id: UUID) => ["knowledge-sets", id] as const,
  visitSlots: ["visit-slots"] as const,
  visitBookings: (campaignId?: UUID) => ["visit-bookings", campaignId ?? "all"] as const,
};

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 15_000,
        refetchOnWindowFocus: true,
        // Retry only what a retry can fix: the network, timeouts and server errors.
        retry: (failures, error) =>
          failures < 2 && error instanceof ApiError && (error.status === 0 || error.status >= 500),
      },
      mutations: { retry: false },
    },
  });
}

/** True when the API refused because of the caller's role. */
export function isForbidden(error: unknown): boolean {
  return error instanceof ApiError && error.status === 403;
}

export const useWorkspace = () => useQuery({ queryKey: keys.workspace, queryFn: api.workspace, staleTime: 60_000 });
export const useTemplates = () => useQuery({ queryKey: keys.templates, queryFn: api.templates, staleTime: 300_000 });
export const useCampaigns = () => useQuery({ queryKey: keys.campaigns, queryFn: api.campaigns });
const isLive = (campaign: CampaignDetail | undefined) =>
  campaign?.status === "running" || campaign?.status === "paused";

/** Polled while calling runs, so the status and run controls follow a run that ends on its own. */
export const useCampaign = (id: UUID) =>
  useQuery({
    queryKey: keys.campaign(id),
    queryFn: () => api.campaign(id),
    refetchInterval: (query) => (isLive(query.state.data) ? 15_000 : false),
  });

export const useCampaignVersion = (id: UUID | undefined, version: number | null | undefined) =>
  useQuery({
    queryKey: keys.campaignVersion(id ?? "", version ?? 0),
    queryFn: () => api.campaignVersion(id!, version!),
    enabled: Boolean(id && version),
    staleTime: Infinity, // published versions never change
  });

export const useEligibility = (id: UUID) =>
  useQuery({ queryKey: keys.eligibility(id), queryFn: () => api.eligibility(id), refetchInterval: 60_000 });

export const useAnalytics = (id: UUID, live: boolean) =>
  useQuery({
    queryKey: keys.analytics(id),
    queryFn: () => api.analytics(id),
    refetchInterval: live ? 15_000 : false,
  });

export const useRuns = (id: UUID, live: boolean) =>
  useQuery({ queryKey: keys.runs(id), queryFn: () => api.runs(id), refetchInterval: live ? 15_000 : false });

export const useCallerIds = () => useQuery({ queryKey: keys.callerIds, queryFn: api.callerIds });
export const useWhatsappTemplates = () =>
  useQuery({ queryKey: keys.whatsappTemplates, queryFn: api.whatsappTemplates });

/** Ready-made templates with their buttons, previewed in this workspace's name. */
export const useWhatsappLibrary = () =>
  useQuery({ queryKey: keys.whatsappLibrary, queryFn: api.whatsappLibrary, staleTime: 300_000 });

export const useWhatsappProfile = () => useQuery({ queryKey: keys.whatsappProfile, queryFn: api.whatsappProfile });

/** The number follow-ups go out from: the workspace's own WhatsApp number, or ReachLoop's. */
export const useWhatsappNumber = () =>
  useQuery({ queryKey: keys.whatsappNumber, queryFn: api.whatsappNumber, staleTime: 300_000 });

/** ReachLoop's calling number, used by campaigns that attach no caller ID of their own. */
export const usePlatformCallerId = () =>
  useQuery({ queryKey: keys.platformCallerId, queryFn: api.platformCallerId, staleTime: 300_000 });

/** Development only: the team phones a test call may ring. */
export const useTestCallSetup = () =>
  useQuery({ queryKey: keys.testCalls, queryFn: api.testCallSetup, staleTime: 300_000 });

/** The number people call and the campaign that answers it. */
export const useInboundLine = () => useQuery({ queryKey: keys.inboundLine, queryFn: api.inboundLine });

export const useCredits = () =>
  useQuery({ queryKey: keys.credits, queryFn: () => api.credits(LIST_LIMITS.creditEntries) });

// Polled, except when the caller's role cannot see them at all.
const poll = (ms: number) => (query: { state: { error: unknown } }) => (isForbidden(query.state.error) ? false : ms);

export const useReviewQueue = () =>
  useQuery({
    queryKey: keys.reviewQueue,
    queryFn: () => api.reviewQueue(LIST_LIMITS.reviewQueue),
    refetchInterval: poll(30_000),
  });

export const useTasks = (status: TaskStatus, enabled = true) =>
  useQuery({
    queryKey: keys.tasks(status),
    queryFn: () => api.tasks(status, LIST_LIMITS.tasks),
    refetchInterval: poll(30_000),
    enabled,
  });

export const useCall = (id: UUID) => useQuery({ queryKey: keys.call(id), queryFn: () => api.call(id) });

// Lists keep the last page on screen while the next one loads, so filtering does not flash.
export const useCalls = (filters: CallFilters) =>
  useQuery({ queryKey: keys.calls(filters), queryFn: () => api.calls(filters), placeholderData: keepPreviousData });
export const useContacts = (filters: ContactFilters) =>
  useQuery({
    queryKey: keys.contacts(filters),
    queryFn: () => api.contacts(filters),
    placeholderData: keepPreviousData,
  });

// Each read of a journey or a conversation is audited, so they are not refetched on window focus.
export const useContactJourney = (id: UUID) =>
  useQuery({ queryKey: keys.contact(id), queryFn: () => api.contact(id), refetchOnWindowFocus: false });
export const useConversation = (id: UUID, enabled = true) =>
  useQuery({
    queryKey: keys.conversation(id),
    queryFn: () => api.conversation(id),
    refetchOnWindowFocus: false,
    enabled,
  });

export const useKnowledgeSets = () => useQuery({ queryKey: keys.knowledgeSets, queryFn: api.knowledgeSets });
export const useKnowledgeSet = (id: UUID) =>
  useQuery({ queryKey: keys.knowledgeSet(id), queryFn: () => api.knowledgeSet(id) });

export const useVisitSlots = () =>
  useQuery({ queryKey: keys.visitSlots, queryFn: () => api.visitSlots(undefined, LIST_LIMITS.visitSlots) });
export const useVisitBookings = (campaignId?: UUID) =>
  useQuery({
    queryKey: keys.visitBookings(campaignId),
    queryFn: () => api.visitBookings(campaignId, LIST_LIMITS.visitBookings),
  });

/** The spec calls were made under: the latest published version, or the draft before the first publish. */
export function useEffectiveSpec(campaignId: UUID | undefined) {
  const campaign = useQuery({
    queryKey: keys.campaign(campaignId ?? ""),
    queryFn: () => api.campaign(campaignId!),
    enabled: Boolean(campaignId),
  });
  const version = useCampaignVersion(campaignId, campaign.data?.current_version);
  const spec = campaign.data?.current_version ? version.data?.spec : campaign.data?.draft_spec;
  return {
    campaign: campaign.data,
    spec,
    isLoading: campaign.isLoading || version.isLoading,
    error: campaign.error ?? version.error,
  };
}

export const useDataAccessCatalogue = () =>
  useQuery({ queryKey: keys.dataAccessCatalogue, queryFn: api.dataAccessCatalogue, staleTime: Infinity });
export const useDataKeys = () => useQuery({ queryKey: keys.dataKeys, queryFn: api.dataKeys });
export const useWebhookEndpoints = () => useQuery({ queryKey: keys.webhookEndpoints, queryFn: api.webhookEndpoints });
export const useWebhookDeliveries = (id: UUID) =>
  useQuery({ queryKey: keys.webhookDeliveries(id), queryFn: () => api.webhookDeliveries(id) });
