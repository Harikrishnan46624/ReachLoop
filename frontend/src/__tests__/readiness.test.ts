import { describe, expect, it } from "vitest";
import type {
  CallerId,
  CampaignSpec,
  KnowledgeSet,
  PlatformCallerId,
  WhatsAppTemplateRecord,
  Workspace,
} from "../api/types";
import { readinessChecks } from "../pages/campaigns/CampaignPublish";

const workspace: Workspace = {
  id: "w",
  name: "Greenfield",
  plan: "pilot",
  regulated_entity: false,
  a2p_declaration_ref: "A2P-1",
};
const caller: CallerId = {
  id: "c1",
  number_e164: "+911401234567",
  series: "140",
  trunk_ref: null,
  declaration_ref: "D-1",
  declared_at: null,
  status: "active",
  created_at: "2026-12-01T00:00:00Z",
};
const knowledge: KnowledgeSet = {
  id: "k1",
  name: "2027",
  version: 1,
  status: "approved",
  embedding_model: null,
  approved_by: "x",
  approved_at: "2026-12-01T00:00:00Z",
  created_at: "2026-12-01T00:00:00Z",
};
const template: WhatsAppTemplateRecord = {
  id: "t1",
  name: "visit_confirmation",
  language: "en-IN",
  category: "utility",
  status: "approved",
  provider_template_id: null,
  updated_at: "2026-12-01T00:00:00Z",
};

function spec(overrides: Partial<CampaignSpec> = {}): CampaignSpec {
  return {
    campaign_type: "promotional",
    sector: "education",
    institution_name: "Greenfield Academy",
    caller_id_ids: ["c1"],
    knowledge: { knowledge_set_id: "k1", max_pack_tokens: 6000 },
    whatsapp_templates: [{ name: "visit_confirmation", category: "utility", language: "en-IN", purpose: "x" }],
    playbook: [
      {
        when: { outcome: "lead", sub_label: "hot" },
        steps: [
          {
            action: "send_whatsapp",
            template: "visit_confirmation",
            anchor: "outcome",
            offset_minutes: 0,
            task_due_minutes: null,
            only_if: [],
          },
        ],
      },
    ],
    ...overrides,
  } as CampaignSpec;
}

const failing = (s: CampaignSpec, callers = [caller], sets = [knowledge], templates = [template], ws = workspace) =>
  readinessChecks(s, ws, callers, sets, templates)
    .filter((c) => !c.ok)
    .map((c) => c.code);

/** The failing check codes when the campaign falls back to the platform's calling number. */
const withPlatform = (s: CampaignSpec, p: PlatformCallerId) =>
  readinessChecks(s, workspace, [caller], [knowledge], [template], p)
    .filter((c) => !c.ok)
    .map((c) => c.code);

describe("readinessChecks", () => {
  it("passes a ready campaign", () => {
    expect(failing(spec())).toEqual([]);
  });

  it("finds each missing piece", () => {
    expect(failing(spec({ institution_name: " " }))).toEqual(["institution_name_missing"]);
    expect(failing(spec(), [caller], [knowledge], [template], { ...workspace, a2p_declaration_ref: null })).toEqual([
      "a2p_not_declared",
    ]);
    expect(failing(spec({ caller_id_ids: [] }))).toEqual(["caller_id_missing"]);
    expect(failing(spec({ knowledge: { knowledge_set_id: null, max_pack_tokens: 6000 } }))).toEqual([
      "knowledge_missing",
    ]);
    expect(failing(spec(), [caller], [{ ...knowledge, status: "draft" }])).toEqual(["knowledge_not_approved"]);
    expect(failing(spec(), [caller], [knowledge], [{ ...template, status: "pending" }])).toEqual([
      "whatsapp_template_not_approved",
    ]);
  });

  it("checks the caller ID series against the campaign type", () => {
    expect(failing(spec(), [{ ...caller, series: "1600" }])).toEqual(["caller_id_series_mismatch"]);
    expect(failing(spec({ campaign_type: "service" }))).toEqual([
      "service_needs_regulated_entity",
      "caller_id_series_mismatch",
    ]);
  });

  it("falls back to ReachLoop's number when no caller ID is attached", () => {
    const platform: PlatformCallerId = {
      number_e164: "+911409876543",
      series: "140",
      declared: true,
      any_series: false,
      trunks_configured: true,
    };
    expect(withPlatform(spec({ caller_id_ids: [] }), platform)).toEqual([]);
    expect(withPlatform(spec({ caller_id_ids: [] }), { ...platform, declared: false })).toEqual([
      "caller_id_not_declared",
    ]);
    expect(withPlatform(spec({ caller_id_ids: [] }), { ...platform, series: null })).toEqual([
      "caller_id_series_mismatch",
    ]);
    // An ordinary landline the platform allows for every campaign type.
    expect(withPlatform(spec({ caller_id_ids: [] }), { ...platform, series: null, any_series: true })).toEqual([]);
    expect(withPlatform(spec({ caller_id_ids: [] }), { ...platform, number_e164: null })).toEqual([
      "caller_id_missing",
    ]);
    // An attached caller ID of the workspace's own is used, whatever ReachLoop's number is.
    expect(withPlatform(spec(), { ...platform, series: null, declared: false })).toEqual([]);
  });

  it("ignores declared templates the playbook never sends", () => {
    expect(failing(spec({ playbook: [] }), [caller], [knowledge], [])).toEqual([]);
  });
});
