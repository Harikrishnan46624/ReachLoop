import { describe, expect, it } from "vitest";
import type { FamilyFunnel, FunnelStep } from "../api/types";
import { biggestDrop, isFunnelGroup, nextActions, peopleHref, rateOf, stuckNotes } from "../lib/funnel";

const step = (over: Partial<FunnelStep> & Pick<FunnelStep, "key">): FunnelStep => ({
  count: 0,
  base: null,
  rate: null,
  stuck: 0,
  groups: [],
  cost_per_family_inr: null,
  trusted: true,
  ...over,
});

const funnel = (over: Partial<FamilyFunnel>): FamilyFunnel => ({
  steps: [],
  biggest_drop: null,
  min_base_for_drop: 20,
  next_actions: [],
  ...over,
});

describe("family funnel wording", () => {
  it("says what each rate is out of", () => {
    expect(rateOf(step({ key: "listed" }))).toBeNull();
    expect(rateOf(step({ key: "visit_booked" }))).toBe("those interested");
    expect(rateOf(step({ key: "visited" }))).toBe("visits that have happened");
  });

  it("lists who is stuck at a step, one note per group", () => {
    expect(stuckNotes(step({ key: "listed" }))).toEqual([]);
    expect(
      stuckNotes(step({ key: "interested", hot_no_visit: 12, groups: [{ key: "interested_no_visit", count: 65 }] })),
    ).toEqual([{ group: "interested_no_visit", text: "65 interested, no visit booked, 12 of them hot" }]);
    expect(
      stuckNotes(
        step({
          key: "visit_booked",
          groups: [
            { key: "visit_upcoming", count: 1 },
            { key: "missed_visit", count: 4 },
            { key: "visit_unmarked", count: 2 },
          ],
        }),
      ).map((n) => n.text),
    ).toEqual(["1 visit still to come", "4 missed the visit, not rebooked", "2 past, attendance not marked"]);
  });

  it("links a group to the People page, and knows its groups", () => {
    expect(peopleHref("c1", "missed_visit")).toBe("/people?campaign=c1&funnel=missed_visit");
    expect(isFunnelGroup("hot_no_visit")).toBe(true);
    expect(isFunnelGroup("toString")).toBe(false);
    expect(isFunnelGroup(null)).toBe(false);
  });

  it("names the biggest drop-off and how many families wait before it", () => {
    const f = funnel({
      steps: [
        step({ key: "talked", count: 100, stuck: 40 }),
        step({ key: "interested", count: 60, base: 100, rate: 0.6, stuck: 45 }),
        step({ key: "visit_booked", count: 15, base: 60, rate: 0.25, stuck: 5 }),
      ],
      biggest_drop: "visit_booked",
    });
    expect(biggestDrop(f)).toBe("25% of interested families booked a visit. 45 families are waiting at this step.");
    expect(biggestDrop({ ...f, biggest_drop: null })).toBeNull();
  });

  it("does not count families whose visit is still to come as dropped off", () => {
    const f = funnel({
      steps: [
        step({
          key: "visit_booked",
          count: 40,
          stuck: 21,
          groups: [
            { key: "visit_upcoming", count: 20 },
            { key: "missed_visit", count: 1 },
          ],
        }),
        step({ key: "visited", count: 19, base: 20, rate: 0.95 }),
      ],
      biggest_drop: "visited",
    });
    expect(biggestDrop(f)).toBe("95% of families came to the visit they booked. 1 family is waiting at this step.");
  });

  it("lists what to do next, ending with attendance to mark", () => {
    const f = funnel({
      next_actions: [
        { key: "hot_no_visit", count: 8 },
        { key: "visit_tomorrow_unconfirmed", count: 1 },
      ],
    });
    const actions = nextActions("c1", f, 3);
    expect(actions.map((a) => [a.title, a.link, a.href])).toEqual([
      ["Call hot leads who have not booked a visit", "See 8 families", "/people?campaign=c1&funnel=hot_no_visit"],
      ["Confirm tomorrow's visits", "See 1 family", "/people?campaign=c1&funnel=visit_tomorrow_unconfirmed"],
      ["Mark attendance for past visits", "Mark 3 visits", "/visits?campaign=c1&unmarked=1"],
    ]);
    expect(nextActions("c1", funnel({}), 0)).toEqual([]);
  });
});
