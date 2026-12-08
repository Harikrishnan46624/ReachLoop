import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ApiError } from "../api/client";
import { BarList } from "../components/charts";
import { ErrorBox } from "../components/feedback";
import { OutcomeView } from "../components/OutcomeView";
import type { Outcome } from "../api/types";

describe("ErrorBox", () => {
  it("lists every problem the server reported", () => {
    render(
      <ErrorBox
        error={
          new ApiError(422, "publish_blocked", "Not ready.", [
            { where: "caller_id_missing", message: "Attach at least one caller ID." },
            { message: "Approve the knowledge set." },
          ])
        }
      />,
    );
    expect(screen.getByText("Not ready.")).toBeInTheDocument();
    expect(screen.getByText("Attach at least one caller ID.")).toBeInTheDocument();
    expect(screen.getByText("Approve the knowledge set.")).toBeInTheDocument();
  });

  it("names a role refusal", () => {
    render(<ErrorBox error={new ApiError(403, "http_403", "Your role cannot do this.")} />);
    expect(screen.getByText("Not allowed")).toBeInTheDocument();
  });
});

describe("BarList", () => {
  it("labels each bar with its value and share and skips zeros", () => {
    render(
      <BarList
        data={[
          { key: "lead", label: "Lead", value: 30 },
          { key: "unclear", label: "Unclear", value: 10 },
          { key: "none", label: "Nothing", value: 0 },
        ]}
      />,
    );
    expect(screen.getByRole("img", { name: "Lead: 30 (75%)" })).toBeInTheDocument();
    expect(screen.getByRole("img", { name: "Unclear: 10 (25%)" })).toBeInTheDocument();
    expect(screen.queryByText("Nothing")).not.toBeInTheDocument();
  });

  it("says so when there is no data", () => {
    render(<BarList data={[]} empty="No calls yet." />);
    expect(screen.getByText("No calls yet.")).toBeInTheDocument();
  });
});

describe("OutcomeView", () => {
  const outcome: Outcome = {
    id: "o1",
    call_attempt_id: "c1",
    label: "lead",
    sub_label: "warm",
    confidence: 0.55,
    language: "en-IN",
    fields: { grade: "Grade 1" },
    summary: "Model summary.",
    next_action: "send_brochure",
    validation_status: "needs_review",
    model_id: "m",
    prompt_version: "p@1",
    analysis: {},
    review_label: null,
    review: null,
    reviewed_by: null,
    reviewed_at: null,
    actioned_at: null,
    created_at: "2026-12-08T10:00:00Z",
  };

  it("shows the model's verdict before review", () => {
    render(<OutcomeView outcome={outcome} spec={undefined} />);
    expect(screen.getByText("Warm")).toBeInTheDocument();
    expect(screen.getByText("Send brochure")).toBeInTheDocument();
    expect(screen.getByText("Model summary.")).toBeInTheDocument();
  });

  it("shows the reviewer's verdict once reviewed, and what the model said", () => {
    render(
      <OutcomeView
        outcome={{
          ...outcome,
          validation_status: "reviewed",
          analysis: { conflicts: ["The grade in the details is not in the transcript."] },
          review_label: "lead",
          reviewed_by: "api_key:bd942711-79f5-4265-b5e9-76490a0709ad",
          reviewed_at: "2026-12-08T10:05:00Z",
          review: {
            outcome: "lead",
            sub_label: "hot",
            next_action: "send_visit_confirmation",
            summary: "Reviewer summary.",
            fields: { grade: "Grade 2" },
            note: "Ready to apply.",
          },
        }}
        spec={undefined}
      />,
    );
    expect(screen.getByText("Hot")).toBeInTheDocument();
    expect(screen.getByText("the model said Lead · Warm")).toBeInTheDocument();
    expect(screen.getByText("Send visit confirmation")).toBeInTheDocument();
    expect(screen.getByText("Reviewer summary.")).toBeInTheDocument();
    expect(screen.getByText("Grade 2")).toBeInTheDocument();
    expect(screen.getByText("API key bd942711")).toBeInTheDocument();
    expect(screen.getByText("Why it was sent for review")).toBeInTheDocument();
    expect(screen.getByText("The grade in the details is not in the transcript.")).toBeInTheDocument();
  });
});
