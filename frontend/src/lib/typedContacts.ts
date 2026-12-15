// Contacts typed into the console go through the same import as a file: the server checks the
// numbers, skips opt-outs, de-duplicates and records the enquiry as consent proof. This module
// turns the typed rows into that file and its column mapping.

export interface TypedField {
  key: string;
  label: string;
  required: boolean;
}

/** One person as typed: field key to value. Empty strings are empty cells. */
export type TypedRow = Record<string, string>;

const cell = (s: string) => (/[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s);

/** One column per field, named by its label; a label used twice gets the field key added. */
export function typedColumns(fields: TypedField[]): Record<string, string> {
  const seen = new Set<string>();
  const columns: Record<string, string> = {};
  for (const f of fields) {
    const name = seen.has(f.label.toLowerCase()) ? `${f.label} (${f.key})` : f.label;
    seen.add(name.toLowerCase());
    columns[f.key] = name;
  }
  return columns;
}

export function isBlankRow(row: TypedRow): boolean {
  return Object.values(row).every((v) => !v.trim());
}

/** The labels of required fields this row leaves empty. */
export function missingRequired(row: TypedRow, fields: TypedField[]): string[] {
  return fields.filter((f) => f.required && !row[f.key]?.trim()).map((f) => f.label);
}

/** The CSV for the rows and the mapping that matches each field to its own column. */
export function buildTypedImport(
  rows: TypedRow[],
  fields: TypedField[],
): { csv: string; mapping: Record<string, string> } {
  const mapping = typedColumns(fields);
  const header = fields.map((f) => cell(mapping[f.key]!)).join(",");
  const lines = rows
    .filter((r) => !isBlankRow(r))
    .map((r) => fields.map((f) => cell((r[f.key] ?? "").trim())).join(","));
  return { csv: [header, ...lines].join("\r\n") + "\r\n", mapping };
}
