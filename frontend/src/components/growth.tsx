// Small pieces shared by the growth screens: a lead's score and an admission stage.

import { STAGE_LABELS, TIER_LABELS } from "../api/growth";
import type { AdmissionStage, LeadTier } from "../api/types";
import { Badge, type Tone } from "./ui";

const TIER_TONES: Record<LeadTier, Tone> = { hot: "red", warm: "amber", cold: "gray" };
const STAGE_TONES: Record<AdmissionStage, Tone> = {
  applied: "blue",
  fee_paid: "violet",
  joined: "green",
  lost: "gray",
};

/** "Hot 75": the tier in words and the score, so colour is never the only signal. */
export function LeadBadge({ tier, score }: { tier: LeadTier | null; score: number | null }) {
  if (!tier || score === null) return null;
  return (
    <Badge tone={TIER_TONES[tier]} className="tabular-nums">
      <span title={`Lead score ${score} of 100`}>
        {TIER_LABELS[tier]} {score}
      </span>
    </Badge>
  );
}

export function AdmissionBadge({ stage }: { stage: AdmissionStage | null }) {
  if (!stage) return null;
  return <Badge tone={STAGE_TONES[stage]}>{STAGE_LABELS[stage]}</Badge>;
}
