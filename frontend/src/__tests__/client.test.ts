import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, request, toApiError } from "../api/client";
import { errorMessage } from "../components/feedback";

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

describe("request ids", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("keeps the server's request id on an error, and quotes it for a server fault", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: "boom" }), {
            status: 500,
            headers: { "Content-Type": "application/json", "X-Request-ID": "3f2a9c0d11aa4b7e9d3c5e6f7a8b9c0d" },
          }),
      ),
    );
    const error = await request("/v1/campaigns").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).requestId).toBe("3f2a9c0d11aa4b7e9d3c5e6f7a8b9c0d");
    expect(errorMessage(error)).toMatch(/Reference: 3f2a9c0d11aa4b7e9d3c5e6f7a8b9c0d$/);
  });
});
