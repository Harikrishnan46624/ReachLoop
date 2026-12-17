// The people in this campaign and the details they were added with: one column per campaign
// field, so what the upload or typed list gave is visible without opening each person.

import { ChevronLeft, ChevronRight, Search, Users } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link } from "react-router";
import { isForbidden, useContacts } from "../../api/queries";
import type { CampaignDetail, ContactField, JourneyRow } from "../../api/types";
import { ErrorBox } from "../../components/feedback";
import { Card, CardHeader, EmptyState, Input, Notice, Spinner, StatusBadge } from "../../components/ui";
import { formatCount, formatDate, formatDateTime } from "../../lib/format";
import { CONTACT_STATUSES, languageName } from "../../lib/labels";
import { PageButton } from "../people/People";

const PAGE = 50;

/** One field's value for one person, read from where the import stored it. */
function fieldValue(field: ContactField, row: JourneyRow): string {
  switch (field.key) {
    case "phone":
      return row.phone_masked;
    case "contact_name":
      return row.name ?? "None";
    case "enquiry_date":
      return formatDate(row.enquiry_at);
    case "enquiry_source":
      return row.enquiry_source ?? "None";
    case "preferred_language":
      return languageName(row.language);
  }
  const value = row.fields[field.key];
  if (value === null || value === undefined || value === "") return "None";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (field.type === "date" && typeof value === "string") return formatDate(value);
  if (typeof value === "string" || typeof value === "number") return String(value);
  return JSON.stringify(value);
}

/** A count set beside a panel's title: the label, then the figure. */
export function Figure({ label, value }: { label: ReactNode; value: ReactNode }) {
  return (
    <div className="flex items-baseline gap-2 whitespace-nowrap">
      <span className="text-sm text-muted">{label}</span>
      <span className="text-xl leading-none font-semibold text-ink tabular-nums">{value}</span>
    </div>
  );
}

export function CampaignContactList({ campaign, total }: { campaign: CampaignDetail; total?: number }) {
  const [typed, setTyped] = useState("");
  const [q, setQ] = useState("");
  const [offset, setOffset] = useState(0);
  // WhatsApp agreement is kept as a consent record, not on the contact, so it has no column.
  const fields = campaign.draft_spec.contact_fields.filter((f) => f.key !== "whatsapp_opt_in");
  // The first column names the row (the student, in the admissions template) and opens the person.
  const lead = fields[0]?.key;

  // The search is sent once typing pauses, so each key does not start a request.
  const latest = useRef(typed);
  useEffect(() => {
    latest.current = typed;
    const timer = setTimeout(() => {
      setQ(latest.current.trim());
      setOffset(0);
    }, 300);
    return () => clearTimeout(timer);
  }, [typed]);

  const people = useContacts({ campaign_id: campaign.id, q: q || undefined, limit: PAGE, offset });
  const data = people.data;

  if (isForbidden(people.error)) {
    return (
      <Notice tone="amber" title="Contact details are not available for your role">
        Names and details need the counsellor, reviewer, campaign manager, admin or owner role.
      </Notice>
    );
  }

  return (
    <Card>
      <CardHeader
        title="Contacts in this campaign"
        description="Everyone added so far, with the details they were added with. Numbers are shown masked; open a person to see their whole journey."
        actions={
          <>
            {total !== undefined && total > 0 && <Figure label="Contacts" value={formatCount(total)} />}
            {(total !== 0 || q || typed) && (
              <div className="relative w-56">
                <Search
                  className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted"
                  aria-hidden
                />
                <Input
                  type="search"
                  value={typed}
                  onChange={(e) => setTyped(e.target.value)}
                  placeholder="Name or last 4 digits"
                  aria-label="Search contacts in this campaign"
                  className="pl-9"
                />
              </div>
            )}
          </>
        }
      />
      {people.error ? (
        <div className="px-5 pb-5">
          <ErrorBox error={people.error} title="The contacts could not be loaded" />
        </div>
      ) : !data ? (
        <Spinner />
      ) : data.items.length === 0 ? (
        <EmptyState icon={<Users />} title={q ? "Nobody matches" : "No contacts yet"}>
          {q
            ? "Try another name or the last four digits of the number."
            : "Upload a file or type in contacts above; they are listed here once added."}
        </EmptyState>
      ) : (
        <div className="scroll-edge overflow-x-auto">
          <table className="table">
            <thead>
              <tr>
                {fields.map((f) => (
                  <th key={f.key} className="whitespace-nowrap">
                    {f.label}
                  </th>
                ))}
                <th className="whitespace-nowrap">Added</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((row) => (
                <tr key={row.contact_id}>
                  {fields.map((f) => {
                    const value = fieldValue(f, row);
                    if (f.key === lead)
                      return (
                        <td key={f.key} className="max-w-[16rem] truncate">
                          <Link
                            to={{ pathname: `/people/${row.contact_id}`, search: `?campaign=${campaign.id}` }}
                            className="font-medium text-ink underline-offset-4 hover:text-accent-strong hover:underline"
                            aria-label={`Open ${value === "None" ? row.phone_masked : value}`}
                            title={value.length > 40 ? value : undefined}
                          >
                            {value}
                          </Link>
                        </td>
                      );
                    return (
                      <td
                        key={f.key}
                        title={value.length > 40 ? value : undefined}
                        className={
                          f.key === "phone"
                            ? "font-mono whitespace-nowrap text-ink-2 tabular-nums"
                            : "max-w-[16rem] truncate text-ink-2"
                        }
                      >
                        {value}
                      </td>
                    );
                  })}
                  <td className="whitespace-nowrap text-ink-2">{formatDateTime(row.added_at)}</td>
                  <td>
                    {row.opted_out ? (
                      <StatusBadge status="stopped" label="Opted out" />
                    ) : (
                      <StatusBadge status={row.status} label={CONTACT_STATUSES[row.status]} />
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {data && data.total > PAGE && (
        <div className="flex items-center justify-between border-t border-rule px-5 py-2 text-xs text-muted">
          <span className="tabular-nums">
            {formatCount(offset + 1)} to {formatCount(Math.min(offset + PAGE, data.total))} of {formatCount(data.total)}
          </span>
          <span className="flex gap-1">
            <PageButton
              label="Previous page"
              disabled={offset === 0}
              onClick={() => setOffset(Math.max(0, offset - PAGE))}
            >
              <ChevronLeft className="size-4" aria-hidden />
            </PageButton>
            <PageButton
              label="Next page"
              disabled={offset + PAGE >= data.total}
              onClick={() => setOffset(offset + PAGE)}
            >
              <ChevronRight className="size-4" aria-hidden />
            </PageButton>
          </span>
        </div>
      )}
    </Card>
  );
}
