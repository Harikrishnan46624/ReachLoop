// Words for the family funnel on the Results tab: what each step is, what its rate is out of, who is
// stuck where, and what to do next, in the terms an admissions team uses. Every stuck group links
// to the People page filtered to those families.

import type { FamilyFunnel, FunnelGroup, FunnelStep, FunnelStepKey, UUID } from "../api/types";
import { formatCount, formatPercent } from "./format";

export const STEP_LABELS: Record<FunnelStepKey, string> = {
  listed: "On the list",
  worked: "Tried",
  talked: "Talked to",
  interested: "Interested",
  visit_booked: "Visit booked",
  visited: "Came to the visit",
  applied: "Applied",
  fee_paid: "Fee paid",
  joined: "Joined",
};

/** What a step's rate is a share of, finishing "…% of ___". */
const RATE_OF: Record<FunnelStepKey, string> = {
  listed: "",
  worked: "the list",
  talked: "those tried",
  interested: "those talked to",
  visit_booked: "those interested",
  visited: "visits that have happened",
  applied: "those who came",
  fee_paid: "those who applied",
  joined: "those who paid",
};

/** What a step's rate measures, for the biggest drop-off sentence. */
const DROP_SENTENCE: Record<FunnelStepKey, string> = {
  listed: "",
  worked: "",
  talked: "of the families tried were reached",
  interested: "of the families talked to showed interest",
  visit_booked: "of interested families booked a visit",
  visited: "of families came to the visit they booked",
  applied: "of families who came went on to apply",
  fee_paid: "of applicants paid the fee",
  joined: "of families who paid have joined",
};

/** A group's name, as a filter on the People page. */
export const GROUP_NAMES: Record<FunnelGroup, string> = {
  not_tried: "Not tried yet",
  not_reached: "Tried, not reached yet",
  no_interest: "Talked, no interest recorded",
  interested_no_visit: "Interested, no visit booked",
  hot_no_visit: "Hot leads with no visit booked",
  visit_upcoming: "Visit still to come",
  missed_visit: "Missed the visit, not rebooked",
  visit_unmarked: "Visit past, attendance not marked",
  visit_tomorrow_unconfirmed: "Visiting tomorrow, not confirmed",
  came_no_application: "Came, no application recorded",
  applied_no_fee: "Applied, fee not paid",
  paid_not_joined: "Paid, not joined yet",
  joined: "Joined",
};

export function isFunnelGroup(value: string | null): value is FunnelGroup {
  return value !== null && Object.hasOwn(GROUP_NAMES, value);
}

const plural = (n: number, one: string, many: string) => `${formatCount(n)} ${n === 1 ? one : many}`;

/** A group with its count, as a stuck note on a funnel step. */
function groupText(group: FunnelGroup, n: number): string {
  switch (group) {
    case "not_tried":
      return `${formatCount(n)} not tried yet`;
    case "not_reached":
      return `${formatCount(n)} tried, not reached yet`;
    case "no_interest":
      return `${formatCount(n)} talked, no interest recorded`;
    case "interested_no_visit":
      return `${formatCount(n)} interested, no visit booked`;
    case "hot_no_visit":
      return `${plural(n, "hot lead", "hot leads")} with no visit booked`;
    case "visit_upcoming":
      return `${plural(n, "visit", "visits")} still to come`;
    case "missed_visit":
      return `${formatCount(n)} missed the visit, not rebooked`;
    case "visit_unmarked":
      return `${formatCount(n)} past, attendance not marked`;
    case "visit_tomorrow_unconfirmed":
      return `${formatCount(n)} visiting tomorrow, not confirmed`;
    case "came_no_application":
      return `${formatCount(n)} came, no application recorded`;
    case "applied_no_fee":
      return `${formatCount(n)} applied, fee not paid`;
    case "paid_not_joined":
      return `${formatCount(n)} paid, not joined yet`;
    case "joined":
      return `${formatCount(n)} joined`;
  }
}

/** The People page, filtered to one funnel group of a campaign. */
export function peopleHref(campaignId: UUID, group: FunnelGroup): string {
  return `/people?${new URLSearchParams({ campaign: campaignId, funnel: group }).toString()}`;
}

export function rateOf(step: FunnelStep): string | null {
  return step.key === "listed" ? null : RATE_OF[step.key];
}

export interface StuckNote {
  group: FunnelGroup;
  text: string;
}

/** Who stopped at this step, one note per group, as the lists a counsellor would work from. */
export function stuckNotes(step: FunnelStep): StuckNote[] {
  return step.groups
    .filter((g) => g.count > 0)
    .map(({ key, count }) => ({
      group: key,
      text:
        key === "interested_no_visit" && step.hot_no_visit
          ? `${groupText(key, count)}, ${formatCount(step.hot_no_visit)} of them hot`
          : groupText(key, count),
    }));
}

/** One line naming the step that loses the most families, and how many are waiting there. */
export function biggestDrop(funnel: FamilyFunnel): string | null {
  const step = funnel.steps.find((s) => s.key === funnel.biggest_drop);
  const before = step ? funnel.steps[funnel.steps.indexOf(step) - 1] : undefined;
  if (!step || step.rate === null || !before) return null;
  // Families whose visit is still to come have not dropped off yet.
  const upcoming = before.groups.find((g) => g.key === "visit_upcoming")?.count ?? 0;
  const stuck = step.key === "visited" ? before.stuck - upcoming : before.stuck;
  const waiting = stuck ? ` ${plural(stuck, "family is", "families are")} waiting at this step.` : "";
  return `${formatPercent(step.rate)} ${DROP_SENTENCE[step.key]}.${waiting}`;
}

export interface NextAction {
  key: string;
  title: string;
  detail: string;
  count: number;
  href: string;
  link: string;
}

const ACTIONS: Partial<Record<FunnelGroup, { title: string; detail: string }>> = {
  hot_no_visit: {
    title: "Call hot leads who have not booked a visit",
    detail: "They said they were ready to visit or apply. Offer a slot while the interest is fresh.",
  },
  missed_visit: {
    title: "Rebook families who missed their visit",
    detail: "Families who miss once often come when offered another time.",
  },
  visit_tomorrow_unconfirmed: {
    title: "Confirm tomorrow's visits",
    detail: "Unconfirmed visits are the ones most often missed.",
  },
  came_no_application: {
    title: "Follow up families who came but have not applied",
    detail: "Record their stage if they applied elsewhere in the office, or send the application link.",
  },
};

/** The "do this next" list: the funnel's groups to work first, then attendance to mark. */
export function nextActions(campaignId: UUID, funnel: FamilyFunnel, unmarkedVisits: number): NextAction[] {
  const actions: NextAction[] = funnel.next_actions.flatMap(({ key, count }) => {
    const action = ACTIONS[key];
    return action
      ? [
          {
            key,
            count,
            ...action,
            href: peopleHref(campaignId, key),
            link: `See ${plural(count, "family", "families")}`,
          },
        ]
      : [];
  });
  if (unmarkedVisits > 0) {
    actions.push({
      key: "mark_attendance",
      title: "Mark attendance for past visits",
      detail: "Until visits are marked, who came and the cost per admission are undercounted.",
      count: unmarkedVisits,
      href: `/visits?${new URLSearchParams({ campaign: campaignId, unmarked: "1" }).toString()}`,
      link: `Mark ${plural(unmarkedVisits, "visit", "visits")}`,
    });
  }
  return actions;
}
