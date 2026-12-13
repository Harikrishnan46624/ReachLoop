import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ToastProvider, useToast } from "../components/feedback";
import { ConfirmDialog, Field, Input, Tabs } from "../components/ui";
import { ListEditor } from "../pages/campaigns/setupParts";
import { axeViolations } from "./axe";

const TABS = [
  { key: "results", label: "Results" },
  { key: "setup", label: "Setup" },
  { key: "history", label: "History" },
] as const;
type Key = (typeof TABS)[number]["key"];

function TabsHarness() {
  const [tab, setTab] = useState<Key>("results");
  return (
    <Tabs label="Campaign sections" tabs={[...TABS]} value={tab} onChange={setTab}>
      <p>Showing {tab}</p>
    </Tabs>
  );
}

describe("Tabs", () => {
  it("links each tab to the panel and keeps only the active tab in the Tab order", async () => {
    const { container } = render(<TabsHarness />);
    const list = screen.getByRole("tablist", { name: "Campaign sections" });
    const [results, setup] = within(list).getAllByRole("tab");
    const panel = screen.getByRole("tabpanel");

    expect(results).toHaveAttribute("aria-selected", "true");
    expect(results).toHaveAttribute("tabindex", "0");
    expect(setup).toHaveAttribute("tabindex", "-1");
    expect(results).toHaveAttribute("aria-controls", panel.id);
    expect(panel).toHaveAttribute("aria-labelledby", results!.id);
    expect(await axeViolations(container)).toEqual([]);
  });

  it("moves with the arrow keys, Home and End, wrapping at the ends", async () => {
    const user = userEvent.setup();
    render(<TabsHarness />);
    const tab = (name: string) => screen.getByRole("tab", { name });

    await user.click(tab("Results"));
    await user.keyboard("{ArrowRight}");
    expect(tab("Setup")).toHaveFocus();
    expect(tab("Setup")).toHaveAttribute("aria-selected", "true");
    expect(screen.getByRole("tabpanel")).toHaveTextContent("Showing setup");

    await user.keyboard("{End}");
    expect(tab("History")).toHaveFocus();
    await user.keyboard("{ArrowRight}");
    expect(tab("Results")).toHaveFocus();
    await user.keyboard("{ArrowLeft}");
    expect(tab("History")).toHaveFocus();
    await user.keyboard("{Home}");
    expect(tab("Results")).toHaveAttribute("aria-selected", "true");
  });
});

describe("Field", () => {
  it("describes its control with the hint, and with the error when there is one", async () => {
    const { container, rerender } = render(
      <Field label="Institution name" htmlFor="name" hint="Required to publish.">
        <Input id="name" />
      </Field>,
    );
    const input = screen.getByLabelText("Institution name");
    expect(input).toHaveAccessibleDescription("Required to publish.");
    expect(input).not.toHaveAttribute("aria-invalid");

    rerender(
      <Field label="Institution name" htmlFor="name" hint="Required to publish." error="Enter a name.">
        <Input id="name" />
      </Field>,
    );
    expect(input).toHaveAccessibleDescription("Enter a name.");
    expect(input).toHaveAttribute("aria-invalid", "true");
    expect(await axeViolations(container)).toEqual([]);
  });

  it("leaves a description the caller set alone", () => {
    render(
      <Field label="Key" htmlFor="key" hint="From the CLI.">
        <Input id="key" aria-describedby="elsewhere" />
      </Field>,
    );
    expect(screen.getByLabelText("Key")).toHaveAttribute("aria-describedby", "elsewhere");
  });
});

describe("ConfirmDialog", () => {
  it("is named by its title", () => {
    render(
      <ConfirmDialog open title="Start calling?" confirmLabel="Start" onConfirm={() => {}} onCancel={() => {}}>
        <p>Calls begin within a minute.</p>
      </ConfirmDialog>,
    );
    expect(screen.getByRole("dialog", { name: "Start calling?" })).toBeInTheDocument();
  });
});

function ToastButton({ message, tone }: { message: string; tone?: "success" | "error" }) {
  const toast = useToast();
  return <button onClick={() => toast(message, tone)}>Notify</button>;
}

describe("Toasts", () => {
  afterEach(() => vi.useRealTimers());

  it("announces errors as alerts and confirmations as status, and can be dismissed", () => {
    render(
      <ToastProvider>
        <ToastButton message="Could not save." tone="error" />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByText("Notify"));
    expect(screen.getByRole("alert")).toHaveTextContent("Could not save.");
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(screen.queryByText("Could not save.")).not.toBeInTheDocument();
  });

  it("goes away on its own, but not while the pointer is on it", async () => {
    vi.useFakeTimers();
    render(
      <ToastProvider>
        <ToastButton message="Draft saved." />
      </ToastProvider>,
    );
    fireEvent.click(screen.getByText("Notify"));
    expect(screen.getByRole("status")).toHaveTextContent("Draft saved.");

    const region = screen.getByRole("region", { name: "Notifications" });
    fireEvent.pointerEnter(region);
    await act(async () => {
      vi.advanceTimersByTime(30_000);
    });
    expect(screen.getByText("Draft saved.")).toBeInTheDocument();

    fireEvent.pointerLeave(region);
    await act(async () => {
      vi.advanceTimersByTime(5_000);
    });
    expect(screen.queryByText("Draft saved.")).not.toBeInTheDocument();
  });
});

function ListHarness({ initial }: { initial: string[] }) {
  const [items, setItems] = useState(initial);
  return <ListEditor items={items} onChange={setItems} addLabel="Add a step" itemLabel="Step" />;
}

describe("ListEditor", () => {
  it("keeps each remaining row's text box when a row above it is removed", async () => {
    const user = userEvent.setup();
    render(<ListHarness initial={["Greet", "Ask the course", "Offer a visit"]} />);
    const third = screen.getByRole("textbox", { name: "Step 3" });
    third.focus();

    await user.click(screen.getByRole("button", { name: "Remove step 2" }));

    const boxes = screen.getAllByRole("textbox");
    expect(boxes.map((b) => (b as HTMLTextAreaElement).value)).toEqual(["Greet", "Offer a visit"]);
    // The same element, now the second row: React moved it rather than rewriting the old row.
    expect(boxes[1]).toBe(third);
    expect(boxes[1]).toHaveAccessibleName("Step 2");
  });
});
