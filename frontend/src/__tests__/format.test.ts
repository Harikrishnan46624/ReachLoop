import { describe, expect, it } from "vitest";
import { formatMinutes } from "../pages/campaigns/setupParts";
import {
  actorName,
  formatDuration,
  formatRelative,
  humanize,
  isoToIstLocal,
  istLocalToIso,
  trimSeconds,
} from "../lib/format";

describe("IST conversion", () => {
  it("reads a datetime-local value as IST", () => {
    expect(istLocalToIso("2026-12-12T10:00")).toBe("2026-12-12T10:00:00+05:30");
    expect(new Date(istLocalToIso("2026-12-12T10:00")).toISOString()).toBe("2026-12-12T04:30:00.000Z");
  });

  it("shows any instant in IST, whatever the browser's zone", () => {
    expect(isoToIstLocal("2026-12-12T04:30:00Z")).toBe("2026-12-12T10:00");
    expect(isoToIstLocal("2026-12-12T20:00:00Z")).toBe("2026-12-13T01:30");
  });

  it("round-trips", () => {
    expect(isoToIstLocal(istLocalToIso("2027-01-05T16:45"))).toBe("2027-01-05T16:45");
  });
});

describe("formatting", () => {
  it("humanizes codes", () => {
    expect(humanize("not_interested")).toBe("Not interested");
    expect(humanize(null)).toBe("—");
  });

  it("formats durations and offsets", () => {
    expect(formatDuration(134)).toBe("2 min 14 s");
    expect(formatDuration(42)).toBe("42 s");
    expect(formatMinutes(-1440)).toBe("1 day");
    expect(formatMinutes(4320)).toBe("3 days");
    expect(formatMinutes(90)).toBe("1 h 30 min");
    expect(formatMinutes(15)).toBe("15 min");
  });

  it("formats relative times", () => {
    const now = Date.parse("2026-12-08T10:00:00Z");
    expect(formatRelative("2026-12-08T10:12:00Z", now)).toBe("in 12 min");
    expect(formatRelative("2026-12-08T07:00:00Z", now)).toBe("3 h ago");
    expect(formatRelative("2026-12-06T10:00:00Z", now)).toBe("2 d ago");
  });

  it("trims seconds for time inputs", () => {
    expect(trimSeconds("10:00:00")).toBe("10:00");
    expect(trimSeconds("10:00")).toBe("10:00");
  });
});

describe("actorName", () => {
  it("names audit actors in words", () => {
    expect(actorName("api_key:bd942711-79f5-4265-b5e9-76490a0709ad")).toBe("API key bd942711");
    expect(actorName("system:reachloop")).toBe("ReachLoop");
    expect(actorName("system:operator-cli")).toBe("Platform operator");
    expect(actorName("agent:voice-agent")).toBe("Voice agent");
    expect(actorName("system:retrieval-eval")).toBe("Retrieval eval");
    expect(actorName(null)).toBe("—");
    expect(actorName("something-else")).toBe("something-else");
  });
});
