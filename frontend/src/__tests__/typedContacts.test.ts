import { describe, expect, it } from "vitest";
import { buildTypedImport, isBlankRow, missingRequired, typedColumns } from "../lib/typedContacts";

const FIELDS = [
  { key: "student_name", label: "Student name", required: true },
  { key: "phone", label: "Mobile number", required: true },
  { key: "enquiry_date", label: "Enquiry date", required: false },
  { key: "notes", label: "Notes", required: false },
];

describe("typed contacts", () => {
  it("writes one column per field and maps each field to its own column", () => {
    const { csv, mapping } = buildTypedImport(
      [
        { student_name: "Ananya", phone: "98765 43220", enquiry_date: "2026-12-14", notes: "" },
        { student_name: "", phone: "", enquiry_date: "", notes: "" },
        { student_name: 'Arjun "AJ", K', phone: "9876543221", enquiry_date: "", notes: "Walk-in\nwith father" },
      ],
      FIELDS,
    );
    expect(mapping).toEqual({
      student_name: "Student name",
      phone: "Mobile number",
      enquiry_date: "Enquiry date",
      notes: "Notes",
    });
    expect(csv).toBe(
      "Student name,Mobile number,Enquiry date,Notes\r\n" +
        "Ananya,98765 43220,2026-12-14,\r\n" +
        '"Arjun ""AJ"", K",9876543221,,"Walk-in\nwith father"\r\n',
    );
  });

  it("keeps column names distinct when two fields share a label", () => {
    const columns = typedColumns([
      { key: "a", label: "Name", required: false },
      { key: "b", label: "name", required: false },
    ]);
    expect(columns).toEqual({ a: "Name", b: "name (b)" });
  });

  it("names the required fields a row leaves empty", () => {
    expect(missingRequired({ student_name: " ", phone: "9876543220" }, FIELDS)).toEqual(["Student name"]);
    expect(isBlankRow({ student_name: " ", phone: "" })).toBe(true);
  });
});
