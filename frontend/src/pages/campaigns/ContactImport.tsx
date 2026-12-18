import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, FileSpreadsheet, Keyboard, Pencil, Plus, Trash2, Upload } from "lucide-react";
import { useRef, useState, type DragEvent, type ReactNode } from "react";
import { useSearchParams } from "react-router";
import { api } from "../../api/endpoints";
import { keys } from "../../api/queries";
import type {
  CampaignContacts,
  CampaignDetail,
  ContactField,
  ContactImport as Import,
  ImportField,
} from "../../api/types";
import { ErrorBox, useToast } from "../../components/feedback";
import { useUnsavedChanges } from "../../components/unsaved";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Checkbox,
  Field,
  Input,
  Notice,
  Select,
  Spinner,
  Stat,
  StatRow,
  StatusBadge,
} from "../../components/ui";
import { AddPeople } from "./AddPeople";
import { cn } from "../../lib/cn";
import { downloadText } from "../../lib/download";
import { daysBetween, formatCount, formatDate, formatDateTime, humanize, istToday } from "../../lib/format";
import { IMPORT_COUNTS, LANGUAGE_CODES, LANGUAGES } from "../../lib/labels";
import { buildTypedImport, isBlankRow, missingRequired, type TypedRow } from "../../lib/typedContacts";
import { CampaignContactList, Figure } from "./CampaignContactList";

const ACCEPT = ".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";

const csvCell = (s: string) => (/[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s);

/**
 * A header-only CSV with one column per campaign field, named by the field's label so the
 * upload matches every column on its own. No example row: one left in would be dialled.
 * The byte-order mark makes Excel read non-ASCII labels as UTF-8.
 */
function downloadTemplate(campaign: CampaignDetail) {
  const header = campaign.draft_spec.contact_fields.map((f) => csvCell(f.label)).join(",");
  const slug =
    campaign.name
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-|-$/g, "") || "campaign";
  downloadText(`${slug}-contacts-template.csv`, `﻿${header}\r\n`);
}

const MAX_TYPED_ROWS = 200;

const emptyRow = (fields: ContactField[], keep: TypedRow = {}): TypedRow =>
  Object.fromEntries(fields.map((f) => [f.key, keep[f.key] ?? ""]));

/** One input per field, shaped by its type. */
function TypedInput({
  field,
  id,
  value,
  onChange,
}: {
  field: ContactField;
  id: string;
  value: string;
  onChange: (value: string) => void;
}) {
  switch (field.type) {
    case "language":
      return (
        <Select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
          <option value="">Not known</option>
          {LANGUAGE_CODES.map((code) => (
            <option key={code} value={code}>
              {LANGUAGES[code]}
            </option>
          ))}
        </Select>
      );
    case "boolean":
      return (
        <Select id={id} value={value} onChange={(e) => onChange(e.target.value)}>
          <option value="">Not asked</option>
          <option value="yes">Yes</option>
          <option value="no">No</option>
        </Select>
      );
    case "date":
      return <Input id={id} type="date" max={istToday()} value={value} onChange={(e) => onChange(e.target.value)} />;
    case "integer":
      return <Input id={id} type="number" step={1} value={value} onChange={(e) => onChange(e.target.value)} />;
    case "phone":
      return (
        <Input
          id={id}
          type="tel"
          inputMode="tel"
          autoComplete="off"
          value={value}
          onChange={(e) => onChange(e.target.value)}
        />
      );
    default:
      return <Input id={id} value={value} maxLength={500} onChange={(e) => onChange(e.target.value)} />;
  }
}

/**
 * Contacts that came by phone, walk-in or message, typed one at a time. They are sent as a
 * small file through the same import as an upload, so every check and the consent proof apply.
 */
function TypedEntryStep({
  campaign,
  promotional,
  onCommitted,
  onCancel,
}: {
  campaign: CampaignDetail;
  promotional: boolean;
  onCommitted: (record: Import) => void;
  onCancel: () => void;
}) {
  const fields = campaign.draft_spec.contact_fields;
  const [row, setRow] = useState<TypedRow>(() => emptyRow(fields));
  const [rows, setRows] = useState<TypedRow[]>([]);
  const [tried, setTried] = useState(false);
  const save = useMutation({
    mutationFn: async () => {
      const { csv, mapping } = buildTypedImport(rows, fields);
      const file = new File([csv], `typed-in-${istToday()}.csv`, { type: "text/csv" });
      const uploaded = await api.uploadImport(campaign.id, file);
      return api.commitImport(uploaded.id, mapping, false, null);
    },
    onSuccess: onCommitted,
  });
  // Not while saving: the report opens when the save ends, and the guard must not stop it.
  useUnsavedChanges(!save.isPending && (rows.length > 0 || !isBlankRow(row)));

  const missing = missingRequired(row, fields);
  const full = rows.length >= MAX_TYPED_ROWS;
  const name = (r: TypedRow) =>
    r.student_name || r.contact_name || fields.map((f) => r[f.key]).find(Boolean) || "No name";
  const dateField = fields.find((f) => f.key === "enquiry_date");
  const sourceField = fields.find((f) => f.key === "enquiry_source");

  function add() {
    setTried(true);
    if (missing.length || isBlankRow(row) || full) return;
    setRows([...rows, row]);
    // The next person usually enquired the same day, the same way.
    setRow(emptyRow(fields, { enquiry_date: row.enquiry_date ?? "", enquiry_source: row.enquiry_source ?? "" }));
    setTried(false);
  }

  function edit(index: number) {
    setRow(rows[index]!);
    setRows(rows.filter((_, i) => i !== index));
  }

  return (
    <div>
      <div className="px-5 pt-5 pb-5">
        <p className="max-w-[68ch] text-sm text-ink-2">
          For enquiries that come by phone, walk-in or message. Add each person to the list, then add the list to the
          campaign. The numbers are checked the same way as an uploaded file.
        </p>
        <form
          className="mt-5"
          onSubmit={(e) => {
            e.preventDefault();
            add();
          }}
        >
          <div className="grid gap-x-4 gap-y-3 sm:grid-cols-2 2xl:grid-cols-3">
            {fields.map((f) => {
              const id = `typed-${f.key}`;
              const empty = tried && f.required && !row[f.key]?.trim();
              return (
                <Field
                  key={f.key}
                  htmlFor={id}
                  label={
                    <>
                      {f.label}
                      {f.required && <span className="ml-1 text-error">*</span>}
                    </>
                  }
                  error={empty ? "Needed for every contact." : undefined}
                  hint={
                    f.key === "enquiry_date"
                      ? promotional
                        ? "The day they enquired. Without it, a promotional campaign does not call them."
                        : "The day they enquired."
                      : f.key === "whatsapp_opt_in"
                        ? "Yes only if they agreed to WhatsApp messages; it is recorded as their consent."
                        : undefined
                  }
                >
                  <TypedInput
                    field={f}
                    id={id}
                    value={row[f.key] ?? ""}
                    onChange={(value) => setRow({ ...row, [f.key]: value })}
                  />
                </Field>
              );
            })}
          </div>
          <div className="mt-4 flex flex-wrap items-center gap-3">
            <Button type="submit" icon={<Plus className="size-4" />} disabled={full}>
              Add to list
            </Button>
            {(dateField || sourceField) && (
              <span className="text-xs text-muted">
                {dateField && sourceField
                  ? "The enquiry date and source stay filled in for the next person."
                  : dateField
                    ? "The enquiry date stays filled in for the next person."
                    : "The enquiry source stays filled in for the next person."}
              </span>
            )}
          </div>
          {full && (
            <Notice tone="amber" className="mt-3">
              Add these {MAX_TYPED_ROWS} to the campaign first. For longer lists, upload a file.
            </Notice>
          )}
        </form>
      </div>
      {rows.length > 0 && (
        <div className="overflow-x-auto border-t border-rule">
          <table className="table [&_td]:align-middle">
            <thead>
              <tr>
                <th>#</th>
                <th>Name</th>
                <th>Mobile</th>
                {dateField && <th>Enquiry date</th>}
                <th>
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r, i) => (
                <tr key={i}>
                  <td className="text-muted tabular-nums">{i + 1}</td>
                  <td className="font-medium text-ink">{name(r)}</td>
                  <td className="tabular-nums">{r.phone}</td>
                  {dateField && <td>{r.enquiry_date ? formatDate(r.enquiry_date) : "None"}</td>}
                  <td className="text-right whitespace-nowrap">
                    <Button
                      size="sm"
                      variant="ghost"
                      icon={<Pencil className="size-3.5" />}
                      onClick={() => edit(i)}
                      aria-label={`Edit ${name(r)}`}
                    >
                      Edit
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      icon={<Trash2 className="size-3.5" />}
                      onClick={() => setRows(rows.filter((_, j) => j !== i))}
                      aria-label={`Remove ${name(r)}`}
                    >
                      Remove
                    </Button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {save.error ? (
        <div className="border-t border-rule px-5 py-4">
          <ErrorBox error={save.error} title="The contacts were not added" />
        </div>
      ) : null}
      <div className="flex flex-wrap justify-end gap-2 border-t border-rule px-5 py-3">
        <Button onClick={onCancel} disabled={save.isPending}>
          Cancel
        </Button>
        <Button variant="primary" onClick={() => save.mutate()} loading={save.isPending} disabled={rows.length === 0}>
          {rows.length === 0
            ? "Add contacts to campaign"
            : `Add ${formatCount(rows.length)} ${rows.length === 1 ? "contact" : "contacts"} to campaign`}
        </Button>
      </div>
    </div>
  );
}

/** Every upload into this campaign: they add up, so the list is the campaign's contact history. */
const status = (i: { status: Import["status"] }) =>
  i.status === "committed" ? (
    <StatusBadge status="committed" label="Added" />
  ) : (
    <StatusBadge status="uploaded" label="Not finished" />
  );

function ImportHistory({ data, onOpen }: { data: CampaignContacts; onOpen: (importId: string) => void }) {
  if (!data.imports.length) return null;
  const added = data.imports.filter((i) => i.status === "committed").length;
  return (
    <Card>
      <CardHeader
        title="Added so far"
        description={
          <>
            Each upload or typed list adds to this campaign. Open one to see its report, or finish one that was not
            added.
          </>
        }
        actions={<Figure label="Lists added" value={formatCount(added)} />}
      />
      <div className="overflow-x-auto">
        <table className="table [&_td]:align-middle">
          <thead>
            <tr>
              <th>Source</th>
              <th className="max-sm:hidden">When</th>
              <th className="text-right max-sm:hidden">Rows</th>
              <th className="text-right max-sm:hidden">Added</th>
              <th className="max-sm:hidden">Status</th>
              <th>
                <span className="sr-only">Open</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {data.imports.map((i) => {
              const typed = i.filename.startsWith("typed-in-");
              return (
                <tr key={i.id}>
                  <td>
                    <span className="flex items-center gap-2">
                      {typed ? (
                        <Keyboard className="size-4 shrink-0 text-muted" aria-hidden />
                      ) : (
                        <FileSpreadsheet className="size-4 shrink-0 text-muted" aria-hidden />
                      )}
                      <span className="truncate font-medium text-ink">{typed ? "Typed in" : i.filename}</span>
                    </span>
                    <span className="mt-1 flex flex-wrap items-center gap-2 text-xs text-muted sm:hidden">
                      {formatDateTime(i.committed_at ?? i.created_at)}
                      {status(i)}
                    </span>
                  </td>
                  <td className="whitespace-nowrap text-ink-2 max-sm:hidden">
                    {formatDateTime(i.committed_at ?? i.created_at)}
                  </td>
                  <td className="text-right tabular-nums max-sm:hidden">{formatCount(i.row_count)}</td>
                  <td className="text-right tabular-nums max-sm:hidden">
                    {i.added_to_campaign === null ? "None" : formatCount(i.added_to_campaign)}
                  </td>
                  <td className="max-sm:hidden">{status(i)}</td>
                  <td className="text-right">
                    <Button size="sm" variant="ghost" onClick={() => onOpen(i.id)}>
                      {i.status === "committed" ? "Report" : "Finish"}
                    </Button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </Card>
  );
}

function UploadStep({ campaign, onUploaded }: { campaign: CampaignDetail; onUploaded: (record: Import) => void }) {
  const input = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);
  const upload = useMutation({
    mutationFn: (file: File) => api.uploadImport(campaign.id, file),
    onSuccess: onUploaded,
  });

  function pick(files: FileList | null) {
    const file = files?.[0];
    if (file) upload.mutate(file);
  }

  function drop(event: DragEvent) {
    event.preventDefault();
    setDragging(false);
    pick(event.dataTransfer.files);
  }

  return (
    <div className="px-5 py-5">
      <p className="max-w-[68ch] text-sm text-ink-2">
        A CSV or Excel file with one enquiry per row. You match its columns to the campaign’s fields next.
      </p>
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={drop}
        className={cn(
          "mt-4 flex flex-col items-center justify-center rounded-card border border-dashed px-6 py-7 text-center",
          "transition-[background-color,border-color] duration-(--dur-micro) ease-out",
          dragging ? "border-accent bg-accent-soft" : "border-edge bg-paper-2",
        )}
      >
        <FileSpreadsheet className="size-8 text-muted" aria-hidden />
        <p className="mt-2 text-sm text-ink-2">Drop a .csv or .xlsx file here, or</p>
        <Button
          className="mt-3"
          variant="primary"
          icon={<Upload className="size-4" />}
          loading={upload.isPending}
          onClick={() => input.current?.click()}
        >
          Choose a file
        </Button>
        <input ref={input} type="file" accept={ACCEPT} className="hidden" onChange={(e) => pick(e.target.files)} />
      </div>
      <div className="mt-3 flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
        <p className="max-w-[64ch] text-xs text-muted">
          Needed for every row:{" "}
          {campaign.draft_spec.contact_fields
            .filter((f) => f.required)
            .map((f) => f.label)
            .join(", ")}
          . Every other column is optional. Numbers are checked, de-duplicated and stored encrypted; numbers that opted
          out are skipped. Not sure of the columns? Download the template and fill it in.
        </p>
        <Button
          size="sm"
          icon={<Download className="size-3.5" />}
          onClick={() => downloadTemplate(campaign)}
          title="A CSV with a column for each of this campaign's fields"
        >
          Download template
        </Button>
      </div>
      {upload.error ? <ErrorBox error={upload.error} title="The file was not accepted" className="mt-4" /> : null}
    </div>
  );
}

/**
 * The enquiry date is the legal basis for a promotional call (7 days from the enquiry), so a row
 * without one is not dialled. Instead of a date column, the uploader can state one date for the
 * rows that have none; it is recorded as stated, not read from the file.
 */
function StatedEnquiryDate({
  value,
  onChange,
  hasColumn,
  promotional,
}: {
  value: string;
  onChange: (value: string) => void;
  hasColumn: boolean;
  promotional: boolean;
}) {
  const today = istToday();
  const age = value ? daysBetween(value, today) : null;
  return (
    <div className="space-y-2">
      <Field
        label={hasColumn ? "Enquiry date for rows with an empty date" : "When did these people enquire?"}
        htmlFor="stated-enquiry-date"
        hint={
          hasColumn
            ? "Used only where the file's enquiry date is empty."
            : "Your file has no enquiry date column, so this date is used for every row."
        }
      >
        <Input
          id="stated-enquiry-date"
          type="date"
          max={today}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          className="w-48"
        />
      </Field>
      {promotional && !value && !hasColumn && (
        <Notice tone="amber" title="Without an enquiry date these contacts are added but not called">
          Promotional calls are allowed only within 7 days of an enquiry. Enter the date these people enquired, or their
          consent must be recorded before they can be called.
        </Notice>
      )}
      {promotional && age !== null && age >= 7 && (
        <Notice tone="amber" title="That date is more than 7 days ago">
          Contacts with this enquiry date cannot be called without recorded consent.
        </Notice>
      )}
    </div>
  );
}

function MappingStep({
  record,
  fields,
  promotional,
  onCommitted,
  onCancel,
}: {
  record: Import;
  fields: ImportField[];
  promotional: boolean;
  onCommitted: (record: Import) => void;
  onCancel: () => void;
}) {
  const [mapping, setMapping] = useState<Record<string, string | null>>(() => {
    const initial: Record<string, string | null> = {};
    for (const f of fields) initial[f.key] = record.suggested_mapping[f.key] ?? null;
    return initial;
  });
  const [keepUnmapped, setKeepUnmapped] = useState(false);
  const [statedDate, setStatedDate] = useState("");
  const dateField = fields.find((f) => f.key === "enquiry_date");
  const askDate = Boolean(dateField && !dateField.required);
  const commit = useMutation({
    mutationFn: () => api.commitImport(record.id, mapping, keepUnmapped, (askDate && statedDate) || null),
    onSuccess: onCommitted,
  });

  const used = new Set(Object.values(mapping).filter(Boolean));
  const unmapped = record.headers.filter((h) => !used.has(h));
  const missing = fields.filter((f) => f.required && !mapping[f.key]);
  const twice = record.headers.filter((h) => Object.values(mapping).filter((v) => v === h).length > 1);
  const futureDate = Boolean(statedDate) && statedDate > istToday();

  return (
    <Card>
      <CardHeader
        title="Match columns to fields"
        description={`${record.filename}, ${formatCount(record.row_count)} rows. We suggested a match for each field; check them before adding the contacts.`}
      />
      <div className="overflow-x-auto">
        <table className="table">
          <thead>
            <tr>
              <th>Campaign field</th>
              <th>Column in your file</th>
            </tr>
          </thead>
          <tbody>
            {fields.map((f) => (
              <tr key={f.key}>
                <td>
                  <div className="font-medium text-ink">
                    {f.label}
                    {f.required && <span className="ml-1 text-error">*</span>}
                  </div>
                  <div className="text-xs text-muted">
                    {humanize(f.type)}
                    {f.key === "whatsapp_opt_in" && ". A “yes” is recorded as consent to WhatsApp."}
                  </div>
                </td>
                <td className="w-1/2">
                  <Select
                    aria-label={`Column for ${f.label}`}
                    value={mapping[f.key] ?? ""}
                    onChange={(e) => setMapping({ ...mapping, [f.key]: e.target.value || null })}
                    className={cn(f.required && !mapping[f.key] && "border-error/40")}
                  >
                    <option value="">Leave empty</option>
                    {record.headers.map((h) => (
                      <option key={h} value={h}>
                        {h}
                      </option>
                    ))}
                  </Select>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <CardBody className="space-y-3 border-t border-rule">
        {askDate && (
          <StatedEnquiryDate
            value={statedDate}
            onChange={setStatedDate}
            hasColumn={Boolean(mapping.enquiry_date)}
            promotional={promotional}
          />
        )}
        {unmapped.length > 0 && (
          <div>
            <div className="text-sm text-ink-2">Columns not used:</div>
            <div className="mt-1 flex flex-wrap gap-1.5">
              {unmapped.map((h) => (
                <Badge key={h}>{h}</Badge>
              ))}
            </div>
            <Checkbox
              className="mt-2"
              checked={keepUnmapped}
              onChange={(e) => setKeepUnmapped(e.target.checked)}
              label="Keep these columns with each contact"
              hint="Off by default: keep only what the calls need."
            />
          </div>
        )}
        {missing.length > 0 && (
          <Notice tone="amber">Match a column for: {missing.map((f) => f.label).join(", ")}.</Notice>
        )}
        {twice.length > 0 && (
          <Notice tone="amber">These columns are matched to more than one field: {twice.join(", ")}.</Notice>
        )}
        {futureDate && <Notice tone="amber">The enquiry date cannot be in the future.</Notice>}
        {commit.error ? <ErrorBox error={commit.error} title="The contacts were not added" /> : null}
      </CardBody>
      <div className="flex justify-end gap-2 border-t border-rule bg-paper-2 px-5 py-3">
        <Button onClick={onCancel} disabled={commit.isPending}>
          Use another file
        </Button>
        <Button
          variant="primary"
          onClick={() => commit.mutate()}
          loading={commit.isPending}
          disabled={missing.length > 0 || futureDate}
        >
          Add {formatCount(record.row_count)} rows
        </Button>
      </div>
    </Card>
  );
}

function ReportStep({
  record,
  promotional,
  onAnother,
}: {
  record: Import;
  promotional: boolean;
  onAnother: () => void;
}) {
  const report = record.report;
  if (!report) return null;
  const issues = report.issues ?? [];
  const value = (key: string) => (typeof report[key] === "number" ? report[key] : 0);
  const stated = typeof report.stated_enquiry_date === "string" ? report.stated_enquiry_date : null;
  const undated = value("no_enquiry_date");

  function downloadIssues() {
    const lines = [
      "row,field,severity,code,message",
      ...issues.map((i) => [i.row, i.field ?? "", i.severity, i.code, quote(i.message)].join(",")),
    ];
    downloadText(`${record.filename.replace(/\.\w+$/, "")}-issues.csv`, lines.join("\n"));
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-start gap-4">
        <Notice tone="green" title="Contacts added" className="min-w-0 flex-[1_1_28rem]">
          {record.filename} was imported {formatDateTime(record.committed_at)}.
          {stated && value("enquiry_date_stated") > 0 && (
            <>
              {" "}
              {formatCount(value("enquiry_date_stated"))} rows without an enquiry date used {formatDate(stated)}, as you
              entered it.
            </>
          )}
        </Notice>
        <Button variant="primary" icon={<Plus className="size-4" />} onClick={onAnother}>
          Add more contacts
        </Button>
      </div>
      {promotional && undated > 0 && (
        <Notice
          tone="amber"
          title={`${formatCount(undated)} ${undated === 1 ? "contact has" : "contacts have"} no enquiry date`}
        >
          {undated === 1 ? "It was" : "They were"} added, but promotional calls are allowed only within 7 days of an
          enquiry, so they are not called until consent is recorded. To call them, upload the file again with the date
          they enquired.
        </Notice>
      )}
      <StatRow>
        <Stat label="Rows in file" value={formatCount(report.rows)} />
        <Stat label="Added to campaign" value={formatCount(value("added_to_campaign"))} tone="good" />
        <Stat
          label="Rejected"
          value={formatCount(report.rejected)}
          tone={report.rejected ? "bad" : "default"}
          hint="Fix and upload these again"
        />
        <Stat label="Duplicates in file" value={formatCount(report.duplicates_in_file)} />
      </StatRow>
      {report.enquiries_older_than_7_days > 0 && (
        <Notice
          tone="amber"
          title={`${formatCount(report.enquiries_older_than_7_days)} ${report.enquiries_older_than_7_days === 1 ? "enquiry is" : "enquiries are"} older than 7 days`}
        >
          Without recorded consent these contacts cannot be called: the rules allow calls only within 7 days of an
          enquiry.
        </Notice>
      )}
      <div className="grid gap-6 lg:grid-cols-[22rem_minmax(0,1fr)]">
        <Card className="self-start">
          <CardHeader title="Breakdown" />
          <div className="overflow-x-auto">
            <table className="table">
              <tbody>
                {/* Only the counts the server reported: a missing count is unknown, not zero. */}
                {IMPORT_COUNTS.filter((c) => typeof report[c.key] === "number").map((c) => (
                  <tr key={c.key}>
                    <td className="text-ink-2">{c.label}</td>
                    <td className="text-right font-medium tabular-nums">{formatCount(value(c.key))}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
        <Card>
          <CardHeader
            title="Rows with problems"
            description={report.issues_truncated ? "Only the first problems are listed." : undefined}
            actions={
              issues.length > 0 && (
                <Button size="sm" icon={<Download className="size-3.5" />} onClick={downloadIssues}>
                  Download
                </Button>
              )
            }
          />
          {issues.length ? (
            <div className="max-h-[28rem] overflow-auto">
              <table className="table">
                <thead className="sticky top-0">
                  <tr>
                    <th>Row</th>
                    <th>Field</th>
                    <th>Problem</th>
                  </tr>
                </thead>
                <tbody>
                  {issues.map((issue, i) => (
                    <tr key={i}>
                      <td className="tabular-nums">{issue.row}</td>
                      <td className="text-ink-2">{issue.field ? humanize(issue.field) : "None"}</td>
                      <td>
                        <Badge
                          tone={issue.severity === "error" ? "red" : issue.severity === "duplicate" ? "gray" : "amber"}
                          className="mr-2"
                        >
                          {humanize(issue.severity)}
                        </Badge>
                        {issue.message}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <CardBody>
              <p className="text-sm text-muted">Every row was clean.</p>
            </CardBody>
          )}
        </Card>
      </div>
    </div>
  );
}

/** One side of the Upload / Type in switch: a pressed button, drawn as the selected segment. */
function Segment({
  pressed,
  icon,
  onClick,
  children,
}: {
  pressed: boolean;
  icon: ReactNode;
  onClick: () => void;
  children: ReactNode;
}) {
  return (
    <button
      type="button"
      aria-pressed={pressed}
      onClick={onClick}
      className={cn(
        "relative inline-flex h-8 items-center gap-1.5 rounded-[5px] border px-3 text-[13px] font-medium whitespace-nowrap",
        "transition-[background-color,border-color,color,transform] duration-(--dur-micro) ease-out active:translate-y-px",
        "before:absolute before:inset-x-0 before:-inset-y-1.5 before:content-[''] [&>svg]:size-4 [&>svg]:shrink-0",
        pressed
          ? "border-accent bg-accent-soft text-accent-strong"
          : "border-transparent text-ink-2 hover:bg-paper-3 hover:text-ink active:bg-paper-3",
      )}
    >
      {icon}
      {children}
    </button>
  );
}

/** One CSV cell, quoted. */
const quote = (s: string) => `"${s.replace(/"/g, '""')}"`;

export function ContactImport({ campaign }: { campaign: CampaignDetail }) {
  const [params, setParams] = useSearchParams();
  const queryClient = useQueryClient();
  const toast = useToast();
  const importId = params.get("import");
  const typing = params.get("add") === "typed";
  const [fresh, setFresh] = useState<Import | null>(null);
  const history = useQuery({
    queryKey: keys.campaignImports(campaign.id),
    queryFn: () => api.campaignImports(campaign.id),
    enabled: !importId,
  });

  // Keep the import in the URL so a reload resumes the mapping or shows the report again.
  const stored = useQuery({
    queryKey: keys.contactImport(importId ?? ""),
    queryFn: () => api.contactImport(importId!),
    enabled: Boolean(importId) && fresh?.id !== importId,
  });
  const record = fresh?.id === importId ? fresh : stored.data;

  function show(next: Import | null) {
    setFresh(next);
    setParams(
      (current) => {
        if (next) current.set("import", next.id);
        else current.delete("import");
        current.delete("add");
        return current;
      },
      { replace: true },
    );
  }

  /** Open an earlier upload: its report, or its column matching if it was never added. */
  function open(id: string) {
    setFresh(null);
    setParams(
      (current) => {
        current.set("import", id);
        current.delete("add");
        return current;
      },
      { replace: true },
    );
  }

  function setTyping(on: boolean) {
    setParams(
      (current) => {
        if (on) current.set("add", "typed");
        else current.delete("add");
        return current;
      },
      { replace: true },
    );
  }

  function committed(done: Import) {
    queryClient.invalidateQueries({ queryKey: keys.campaign(campaign.id) });
    queryClient.invalidateQueries({ queryKey: keys.contactLists });
    const added = Number(done.report?.added_to_campaign ?? 0);
    toast(`${formatCount(added)} ${added === 1 ? "contact" : "contacts"} added.`);
    show(done);
  }

  if (importId && !record) {
    if (stored.isLoading) return <Spinner />;
    return (
      <div className="space-y-4">
        <ErrorBox error={stored.error} />
        <Button onClick={() => show(null)}>Start a new upload</Button>
      </div>
    );
  }

  const promotional = campaign.draft_spec.campaign_type === "promotional";

  if (!record) {
    const closed = campaign.status === "completed" || campaign.status === "archived";
    const live = campaign.status === "running" || campaign.status === "paused";
    const unfinished = history.data?.imports.filter((i) => i.status !== "committed") ?? [];
    return (
      <div className="space-y-6">
        {history.error ? <ErrorBox error={history.error} title="The earlier uploads could not be loaded" /> : null}
        {unfinished.length > 0 && (
          <Notice tone="amber" title="Some uploads are not finished">
            <ul className="space-y-1">
              {unfinished.map((i) => (
                <li key={i.id} className="flex flex-wrap items-center gap-x-3">
                  <span>
                    {i.filename}, {formatCount(i.row_count)} rows not added yet.
                  </span>
                  <Button size="sm" variant="ghost" onClick={() => open(i.id)}>
                    Finish
                  </Button>
                </li>
              ))}
            </ul>
          </Notice>
        )}

        {closed ? (
          <Notice tone="amber" title={`This campaign is ${campaign.status}`}>
            Contacts cannot be added to a completed or archived campaign. Start a new campaign for new enquiries.
          </Notice>
        ) : (
          <Card>
            <CardHeader
              title="Add contacts"
              description={
                <>
                  Add contacts whenever they come in, as often as you need. Each list adds to this campaign: a number
                  already in it is not added twice, and a newer enquiry date updates that person.
                  {live && " New contacts are called in the current run."}
                </>
              }
              actions={
                <div
                  role="group"
                  aria-label="How to add contacts"
                  className="inline-flex rounded-control border border-rule bg-paper-2 p-0.5"
                >
                  <Segment pressed={!typing} icon={<Upload />} onClick={() => setTyping(false)}>
                    Upload a file
                  </Segment>
                  <Segment pressed={typing} icon={<Keyboard />} onClick={() => setTyping(true)}>
                    Type in contacts
                  </Segment>
                </div>
              }
            />
            <div className="grid lg:grid-cols-[minmax(0,1fr)_17rem]">
              <div className="min-w-0">
                {typing ? (
                  <TypedEntryStep
                    campaign={campaign}
                    promotional={promotional}
                    onCommitted={committed}
                    onCancel={() => setTyping(false)}
                  />
                ) : (
                  <UploadStep campaign={campaign} onUploaded={show} />
                )}
              </div>
              <aside className="border-t border-rule px-5 py-5 lg:border-t-0 lg:border-l">
                <AddPeople campaign={campaign} />
              </aside>
            </div>
          </Card>
        )}

        <CampaignContactList campaign={campaign} total={history.data?.total_contacts} />
        {history.data && <ImportHistory data={history.data} onOpen={open} />}
      </div>
    );
  }

  if (record.status === "committed")
    return <ReportStep record={record} promotional={promotional} onAnother={() => show(null)} />;

  // The upload answer lists the fields; a reloaded import falls back to the draft's fields.
  const fields =
    record.fields ??
    campaign.draft_spec.contact_fields.map((f) => ({ key: f.key, label: f.label, type: f.type, required: f.required }));

  return (
    <MappingStep
      record={record}
      fields={fields}
      promotional={promotional}
      onCancel={() => show(null)}
      onCommitted={committed}
    />
  );
}
