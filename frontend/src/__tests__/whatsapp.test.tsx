import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { LibraryTemplate } from "../api/types";
import { readDetails, TemplatePreview } from "../components/WhatsAppMessages";

const TEMPLATE: LibraryTemplate = {
  name: "admissions_open",
  category: "marketing",
  language: "en-IN",
  purpose: "Admissions-open announcement",
  header: "Admissions are open",
  body: "Hi {{contact_name}}, admissions are open at {{institution_name}}.",
  footer: "Tap Stop messages to opt out",
  preview: "Hi Priya, admissions are open at Greenfield Academy.",
  variables: ["contact_name", "institution_name"],
  buttons: [
    { text: "Book a campus visit", action: "book_visit", does: "Shows the open visit times" },
    { text: "Explore courses", action: "courses", does: "Opens the course enquiry form" },
    { text: "Talk to a counsellor", action: "call_me_back", does: "Books a call back" },
    { text: "Stop messages", action: "stop", does: "Stops all messages" },
  ],
  status: "approved",
};

describe("TemplatePreview", () => {
  it("shows the message as the parent reads it, with three buttons and the rest behind a list", () => {
    render(<TemplatePreview template={TEMPLATE} />);
    expect(screen.getByText("Admissions are open")).toBeInTheDocument();
    expect(screen.getByText(TEMPLATE.preview)).toBeInTheDocument();
    expect(screen.getByText("Book a campus visit")).toBeInTheDocument();
    expect(screen.queryByText("Stop messages")).not.toBeInTheDocument();
    expect(screen.getByText("See all options")).toBeInTheDocument();
  });
});

describe("readDetails", () => {
  const empty = { website: "", brochure: "", campusName: "", address: "", latitude: "", longitude: "" };

  it("turns the form into the details replies share", () => {
    const { profile, errors } = readDetails({
      ...empty,
      website: " https://greenfield.example.edu ",
      campusName: "Main campus",
      latitude: "10.0159",
      longitude: "76.3419",
    });
    expect(errors).toEqual({});
    expect(profile).toEqual({
      website_url: "https://greenfield.example.edu",
      brochure_url: null,
      campus: { name: "Main campus", address: null, latitude: 10.0159, longitude: 76.3419 },
    });
  });

  it("refuses insecure links and half a location", () => {
    const { profile, errors } = readDetails({ ...empty, brochure: "http://x.example/b.pdf", latitude: "10.01" });
    expect(profile).toBeUndefined();
    expect(errors.brochure).toMatch(/https/);
    expect(errors.longitude).toMatch(/both/);
    expect(readDetails({ ...empty, latitude: "95", longitude: "76" }).errors.latitude).toMatch(/-90 and 90/);
  });
});
