// The platform admin's API (/v1/platform): types, one function per route, and the read hooks.
// Every request here is signed with the platform key, never the workspace key.
// Paths and bodies follow backend/src/reachloop/api/platform_routes.py.

import { useQuery } from "@tanstack/react-query";
import { request, type RequestOptions } from "./client";
import type { UUID } from "./types";

export interface PlatformMe {
  id: UUID;
  name: string;
}

export interface PlatformWorkspace {
  id: UUID;
  name: string;
  plan: string;
  created_at: string;
  status: "active" | "suspended";
  suspended_reason: string | null;
  suspended_at: string | null;
  balance_inr: string;
  spend_30d_inr: string;
  cost_30d_inr: string;
  contacts: number;
  campaigns: number;
  running_campaigns: number;
  calls_30d: number;
  last_call_at: string | null;
}

export interface PlatformKey {
  id: UUID;
  name: string;
  kind: "console" | "data";
  role: string;
  prefix: string;
  status: "active" | "expired" | "revoked";
  support: boolean;
  purpose: string | null;
  scopes: string[];
  created_by: string | null;
  created_at: string;
  expires_at: string | null;
  last_used_at: string | null;
  revoked_at: string | null;
}

export interface PlatformKeyCreated extends PlatformKey {
  key: string;
}

export interface CreditEntry {
  id: UUID;
  delta_inr: string;
  reason: string;
  ref: string | null;
  created_at: string;
}

export interface WorkspaceLogEntry {
  id: number;
  actor_type: string;
  actor_id: string;
  action: string;
  target_type: string | null;
  reason: string | null;
  created_at: string;
}

export interface PlatformWorkspaceDetail extends PlatformWorkspace {
  regulated_entity: boolean;
  a2p_declaration_ref: string | null;
  timezone: string;
  voice_rate_inr_per_minute: string;
  keys: PlatformKey[];
  credit_entries: CreditEntry[];
  log: WorkspaceLogEntry[];
}

export interface WorkspaceCreateIn {
  name: string;
  plan: string;
  regulated_entity?: boolean;
  a2p_declaration_ref?: string | null;
  opening_credit_inr?: string | null;
  opening_credit_ref?: string | null;
}

export interface WorkspaceCreated {
  workspace: PlatformWorkspace;
  owner_key: string;
}

export interface WorkspacePatch {
  name?: string;
  plan?: string;
  regulated_entity?: boolean;
  a2p_declaration_ref?: string | null;
  voice_rate_inr_per_minute?: string;
}

export interface SupportAccess {
  key_id: UUID;
  key: string;
  workspace_id: UUID;
  workspace_name: string;
  expires_at: string;
}

export interface Controls {
  calls_paused: boolean;
  whatsapp_paused: boolean;
  reason: string | null;
  updated_at: string;
  updated_by: string | null;
}

/** Language-model tracing to Langfuse: what the servers' environment allows, and the admin's switch. */
export interface Tracing {
  enabled_in_env: boolean;
  configured: boolean;
  host: string | null;
  capture_content: boolean;
  switch_on: boolean;
  active: boolean;
  updated_at: string;
  updated_by: string | null;
}

export interface Health {
  version: string;
  database: string;
  cache: string;
  jobs_due: number;
  jobs_overdue: number;
  jobs_stuck: number;
  jobs_failed_24h: number;
  calls_24h: number;
  call_failures_24h: number;
  messages_24h: number;
  message_failures_24h: number;
  webhooks_disabled: number;
  runs_running: number;
  runs_paused: number;
}

export interface PlatformOverview {
  workspaces: number;
  suspended: number;
  balance_inr: string;
  spend_30d_inr: string;
  cost_30d_inr: string;
  margin_30d_inr: string;
  calls_30d: number;
  contacts: number;
  controls: Controls;
  health: Health;
  low_balance: PlatformWorkspace[];
}

export interface PlatformAdmin {
  id: UUID;
  name: string;
  email: string | null;
  prefix: string;
  status: "active" | "revoked";
  allowed_cidrs: string[];
  created_by: string | null;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
}

export interface PlatformAdminCreated extends PlatformAdmin {
  key: string;
}

export interface PlatformLogEntry {
  id: number;
  actor: string;
  admin_name: string | null;
  action: string;
  workspace_id: UUID | null;
  workspace_name: string | null;
  target_type: string | null;
  target_id: string | null;
  reason: string | null;
  data: Record<string, unknown>;
  ip: string | null;
  created_at: string;
}

export const PLANS = ["pilot", "starter", "growth", "enterprise"] as const;

const P = "/v1/platform";

function call<T>(path: string, options: RequestOptions = {}): Promise<T> {
  return request<T>(`${P}${path}`, { ...options, key: "platform" });
}

const id = (value: string) => encodeURIComponent(value);

export const platformApi = {
  me: () => call<PlatformMe>("/me"),
  overview: () => call<PlatformOverview>("/overview"),
  health: () => call<Health>("/health"),
  workspaces: () => call<PlatformWorkspace[]>("/workspaces"),
  workspace: (workspaceId: UUID) => call<PlatformWorkspaceDetail>(`/workspaces/${id(workspaceId)}`),
  createWorkspace: (body: WorkspaceCreateIn) => call<WorkspaceCreated>("/workspaces", { method: "POST", body }),
  updateWorkspace: (workspaceId: UUID, body: WorkspacePatch) =>
    call<PlatformWorkspaceDetail>(`/workspaces/${id(workspaceId)}`, { method: "PATCH", body }),
  suspend: (workspaceId: UUID, reason: string) =>
    call<PlatformWorkspaceDetail>(`/workspaces/${id(workspaceId)}/suspend`, { method: "POST", body: { reason } }),
  reactivate: (workspaceId: UUID, reason?: string) =>
    call<PlatformWorkspaceDetail>(`/workspaces/${id(workspaceId)}/reactivate`, {
      method: "POST",
      body: { reason: reason || null },
    }),
  adjustCredit: (workspaceId: UUID, body: { amount_inr: string; ref: string; note?: string | null }) =>
    call<{ entry: CreditEntry; balance_inr: string }>(`/workspaces/${id(workspaceId)}/credits`, {
      method: "POST",
      body,
    }),
  issueKey: (workspaceId: UUID, body: { name: string; role: string }) =>
    call<PlatformKeyCreated>(`/workspaces/${id(workspaceId)}/keys`, { method: "POST", body }),
  revokeKey: (workspaceId: UUID, keyId: UUID, reason?: string) =>
    call<PlatformKey>(`/workspaces/${id(workspaceId)}/keys/${id(keyId)}/revoke`, {
      method: "POST",
      body: { reason: reason || null },
    }),
  openAccess: (workspaceId: UUID, body: { reason: string; minutes: number }) =>
    call<SupportAccess>(`/workspaces/${id(workspaceId)}/access`, { method: "POST", body }),
  controls: () => call<Controls>("/controls"),
  setControls: (body: { calls_paused: boolean; whatsapp_paused: boolean; reason?: string | null }) =>
    call<Controls>("/controls", { method: "PUT", body }),
  tracing: () => call<Tracing>("/tracing"),
  setTracing: (enabled: boolean) => call<Tracing>("/tracing", { method: "PUT", body: { enabled } }),
  admins: () => call<PlatformAdmin[]>("/admins"),
  addAdmin: (body: { name: string; email?: string | null; allowed_cidrs?: string[] }) =>
    call<PlatformAdminCreated>("/admins", { method: "POST", body }),
  revokeAdmin: (adminId: UUID) => call<PlatformAdmin>(`/admins/${id(adminId)}/revoke`, { method: "POST" }),
  audit: (query: { workspace_id?: UUID; before?: number; limit?: number } = {}) =>
    call<PlatformLogEntry[]>("/audit", { query }),
};

export const platformKeys = {
  all: ["platform"] as const,
  me: ["platform", "me"] as const,
  overview: ["platform", "overview"] as const,
  workspaces: ["platform", "workspaces"] as const,
  workspace: (workspaceId: UUID) => ["platform", "workspaces", workspaceId] as const,
  admins: ["platform", "admins"] as const,
  audit: ["platform", "audit"] as const,
  tracing: ["platform", "tracing"] as const,
};

export const usePlatformMe = () => useQuery({ queryKey: platformKeys.me, queryFn: platformApi.me });
export const usePlatformOverview = () =>
  useQuery({ queryKey: platformKeys.overview, queryFn: platformApi.overview, refetchInterval: 60_000 });
export const usePlatformWorkspaces = () =>
  useQuery({ queryKey: platformKeys.workspaces, queryFn: platformApi.workspaces });
export const usePlatformWorkspace = (workspaceId: UUID) =>
  useQuery({ queryKey: platformKeys.workspace(workspaceId), queryFn: () => platformApi.workspace(workspaceId) });
export const usePlatformAdmins = () => useQuery({ queryKey: platformKeys.admins, queryFn: platformApi.admins });
