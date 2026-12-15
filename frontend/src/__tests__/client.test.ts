import { describe, expect, it } from "vitest";
import { ApiError, toApiError } from "../api/client";

describe("toApiError", () => {
  it("reads a service error with check codes", () => {
    const error = toApiError(422, {
      error: {
        code: "publish_blocked",
        message: "The campaign is not ready to publish.",
        details: [{ code: "caller_id_missing", message: "Attach at least one caller ID." }],
      },
    });
    expect(error).toBeInstanceOf(ApiError);
    expect(error.code).toBe("publish_blocked");
    expect(error.message).toBe("The campaign is not ready to publish.");
    expect(error.issues).toEqual([{ where: "caller_id_missing", message: "Attach at least one caller ID." }]);
  });

  it("reads spec validation locations", () => {
    const error = toApiError(422, {
      error: {
        code: "spec_invalid",
        message: "The campaign draft is not valid.",
        details: [
          {
            location: "calling.window_start",
            message: "Value error, the calling window must sit inside the legal window",
          },
        ],
      },
    });
    expect(error.issues[0]).toEqual({
      where: "calling.window_start",
      message: "the calling window must sit inside the legal window",
    });
  });

  it("splits the reviewer's schema errors into place and message", () => {
    const error = toApiError(422, {
      error: {
        code: "review_invalid",
        message: "Does not fit.",
        details: ["sub_label: 'lead' needs one of ['hot', 'warm']"],
      },
    });
    expect(error.issues).toEqual([{ where: "sub_label", message: "'lead' needs one of ['hot', 'warm']" }]);
  });

  it("reads a plain HTTP error", () => {
    const error = toApiError(403, { detail: "Your role cannot do this." });
    expect(error.status).toBe(403);
    expect(error.code).toBe("http_403");
    expect(error.message).toBe("Your role cannot do this.");
  });

  it("reads request validation errors without the body prefix", () => {
    const error = toApiError(422, { detail: [{ loc: ["body", "name"], msg: "Field required", type: "missing" }] });
    expect(error.code).toBe("request_invalid");
    expect(error.issues).toEqual([{ where: "name", message: "Field required" }]);
  });

  it("falls back to a message for an unreadable body", () => {
    expect(toApiError(502, null).message).toMatch(/server had a problem/);
    expect(toApiError(401, "<html>").message).toMatch(/API key/);
  });
});
