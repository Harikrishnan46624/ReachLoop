import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, FileSpreadsheet, Upload } from "lucide-react";
import { useEffect, useRef, useState, type DragEvent } from "react";
import { useSearchParams } from "react-router";
import { api } from "../../api/endpoints";
import { keys } from "../../api/queries";
import type { CampaignDetail, ContactImport as Import, ImportField } from "../../api/types";
import { ErrorBox, useToast } from "../../components/feedback";
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  Checkbox,
  Notice,
  Select,
  Spinner,
  Stat,
} from "../../components/ui";
import { cn } from "../../lib/cn";
import { downloadText } from "../../lib/download";
import { formatCount, formatDateTime, humanize } from "../../lib/format";
import { IMPORT_COUNTS } from "../../lib/labels";

const ACCEPT = ".csv,.xlsx,text/csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";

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
    <Card>
      <CardHeader
        title="Upload contacts"
        description="A CSV or Excel file with one enquiry per row. You match its columns to the campaign's fields next."
      />
      <CardBody>
        <div
          onDragOver={(e) => {
            e.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={drop}
          className={cn(
            "flex flex-col items-center justify-center rounded-lg border-2 border-dashed px-6 py-12 text-center",
            dragging ? "border-brand-600 bg-brand-50" : "border-slate-300",
          )}
        >
          <FileSpreadsheet className="size-10 text-slate-400" aria-hidden />
          <p className="mt-3 text-sm text-slate-700">Drop a .csv or .xlsx file here, or</p>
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
          <p className="mt-4 max-w-lg text-xs text-slate-500">
            Needed for every row:{" "}
            {campaign.draft_spec.contact_fields
              .filter((f) => f.required)
              .map((f) => f.label)
              .join(", ")}
            . Numbers are checked, de-duplicated and stored encrypted; numbers that opted out are skipped.
          </p>
        </div>
        {upload.error ? <ErrorBox error={upload.error} title="The file was not accepted" className="mt-4" /> : null}
      </CardBody>
    </Card>
  );
}

function MappingStep({
  record,
  fields,
  onCommitted,
  onCancel,
}: {
  record: Import;
  fields: ImportField[];
  onCommitted: (record: Import) => void;
  onCancel: () => void;
}) {
  const [mapping, setMapping] = useState<Record<string, string | null>>(() => {
    const initial: Record<string, string | null> = {};
    for (const f of fields) initial[f.key] = record.suggested_mapping[f.key] ?? null;
    return initial;
  });
  const [keepUnmapped, setKeepUnmapped] = useState(false);
  const commit = useMutation({
    mutationFn: () => api.commitImport(record.id, mapping, keepUnmapped),
    onSuccess: onCommitted,
  });

  const used = new Set(Object.values(mapping).filter(Boolean));
  const unmapped = record.headers.filter((h) => !used.has(h));
  const missing = fields.filter((f) => f.required && !mapping[f.key]);
  const twice = record.headers.filter((h) => Object.values(mapping).filter((v) => v === h).length > 1);

  return (
    <Card>
      <CardHeader
        title="Match columns to fields"
        description={`${record.filename} · ${formatCount(record.row_count)} rows. We suggested a match for each field; check them before adding the contacts.`}
      />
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
                <div className="font-medium text-slate-900">
                  {f.label}
                  {f.required && <span className="ml-1 text-red-600">*</span>}
                </div>
                <div className="text-xs text-slate-500">
                  {humanize(f.type)}
                  {f.key === "whatsapp_opt_in" && " · a “yes” is recorded as consent to WhatsApp"}
                </div>
              </td>
              <td className="w-1/2">
                <Select
                  aria-label={`Column for ${f.label}`}
                  value={mapping[f.key] ?? ""}
                  onChange={(e) => setMapping({ ...mapping, [f.key]: e.target.value || null })}
                  className={cn(f.required && !mapping[f.key] && "border-red-300")}
                >
                  <option value="">— Leave empty —</option>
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
      <CardBody className="space-y-3 border-t border-slate-100">
        {unmapped.length > 0 && (
          <div>
            <div className="text-sm text-slate-700">Columns not used:</div>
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
        {commit.error ? <ErrorBox error={commit.error} title="The contacts were not added" /> : null}
      </CardBody>
      <div className="flex justify-end gap-2 border-t border-slate-100 bg-slate-50 px-5 py-3">
        <Button onClick={onCancel} disabled={commit.isPending}>
          Use another file
        </Button>
        <Button
          variant="primary"
          onClick={() => commit.mutate()}
          loading={commit.isPending}
          disabled={missing.length > 0}
        >
          Add {formatCount(record.row_count)} rows
        </Button>
      </div>
    </Card>
  );
}

function ReportStep({ record, onAnother }: { record: Import; onAnother: () => void }) {
  const report = record.report;
  if (!report) return null;
  const issues = report.issues ?? [];
  const value = (key: string) => (typeof report[key] === "number" ? (report[key] as number) : 0);

  function downloadIssues() {
    const quote = (s: string) => `"${s.replace(/"/g, '""')}"`;
    const lines = [
      "row,field,severity,code,message",
      ...issues.map((i) => [i.row, i.field ?? "", i.severity, i.code, quote(i.message)].join(",")),
    ];
    downloadText(`${record.filename.replace(/\.\w+$/, "")}-issues.csv`, lines.join("\n"));
  }

  return (
    <div className="space-y-6">
      <Notice tone="green" title="Contacts added">
        {record.filename} was imported {formatDateTime(record.committed_at)}.
      </Notice>
      <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Stat label="Rows in file" value={formatCount(report.rows)} />
        <Stat label="Added to campaign" value={formatCount(value("added_to_campaign"))} tone="good" />
        <Stat
          label="Rejected"
          value={formatCount(report.rejected)}
          tone={report.rejected ? "bad" : "default"}
          hint="Fix and upload these again"
        />
        <Stat label="Duplicates in file" value={formatCount(report.duplicates_in_file)} />
      </div>
      {report.enquiries_older_than_7_days > 0 && (
        <Notice
          tone="amber"
          title={`${formatCount(report.enquiries_older_than_7_days)} ${report.enquiries_older_than_7_days === 1 ? "enquiry is" : "enquiries are"} older than 7 days`}
        >
          Without recorded consent these contacts cannot be called: the rules allow calls only within 7 days of an
          enquiry.
        </Notice>
      )}
      <div className="grid gap-6 lg:grid-cols-[20rem_1fr]">
        <Card className="self-start">
          <CardHeader title="Breakdown" />
          <table className="table">
            <tbody>
              {/* Only the counts the server reported: a missing count is unknown, not zero. */}
              {IMPORT_COUNTS.filter((c) => typeof report[c.key] === "number").map((c) => (
                <tr key={c.key}>
                  <td className="text-slate-600">{c.label}</td>
                  <td className="text-right font-medium tabular-nums">{formatCount(value(c.key))}</td>
                </tr>
              ))}
            </tbody>
          </table>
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
                      <td className="text-slate-600">{issue.field ? humanize(issue.field) : "—"}</td>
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
              <p className="text-sm text-slate-500">Every row was clean.</p>
            </CardBody>
          )}
        </Card>
      </div>
      <Button icon={<Upload className="size-4" />} onClick={onAnother}>
        Upload another file
      </Button>
    </div>
  );
}

export function ContactImport({ campaign }: { campaign: CampaignDetail }) {
  const [params, setParams] = useSearchParams();
  const queryClient = useQueryClient();
  const toast = useToast();
  const importId = params.get("import");
  const [fresh, setFresh] = useState<Import | null>(null);

  // Keep the import in the URL so a reload resumes the mapping or shows the report again.
  const stored = useQuery({
    queryKey: keys.contactImport(importId ?? ""),
    queryFn: () => api.contactImport(importId!),
    enabled: Boolean(importId) && fresh?.id !== importId,
  });
  const record = fresh?.id === importId ? fresh : stored.data;

  useEffect(() => {
    if (!importId) setFresh(null);
  }, [importId]);

  function show(next: Import | null) {
    setFresh(next);
    if (next) params.set("import", next.id);
    else params.delete("import");
    setParams(params, { replace: true });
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

  if (!record) return <UploadStep campaign={campaign} onUploaded={show} />;

  if (record.status === "committed") return <ReportStep record={record} onAnother={() => show(null)} />;

  // The upload answer lists the fields; a reloaded import falls back to the draft's fields.
  const fields =
    record.fields ??
    campaign.draft_spec.contact_fields.map((f) => ({ key: f.key, label: f.label, type: f.type, required: f.required }));

  return (
    <MappingStep
      record={record}
      fields={fields}
      onCancel={() => show(null)}
      onCommitted={(committed) => {
        queryClient.invalidateQueries({ queryKey: keys.campaign(campaign.id) });
        toast(`${formatCount(Number(committed.report?.added_to_campaign ?? 0))} contacts added.`);
        show(committed);
      }}
    />
  );
}
