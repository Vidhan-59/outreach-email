import ExcelJS from "exceljs"
import { sql } from "@/lib/db"

const GREEN = "FF12432F"

export interface ContactExportRow {
  id: string
  company_id: string
  company: string
  country: string | null
  domain: string
  full_name: string | null
  title: string | null
  role_tier: number | null
  role_reason: string | null
  email: string
  verification_status: string
  verification_score: number | null
  email_source: string
  source_url: string | null
  provider_email_status: string | null
  linkedin_url: string | null
  email_allowed: boolean
  compliance_note: string | null
  lawful_basis: string
  collected_at: string
  verified_at: string | null
  updated_at: string
}

export async function contactRows(opts: { since?: string | null; includeSuppressed?: boolean } = {}): Promise<ContactExportRow[]> {
  const since = opts.since ? new Date(opts.since).toISOString() : "1970-01-01T00:00:00Z"
  return (await sql()`
    SELECT ct.id::text, ct.company_id, c.name AS company, c.country, c.domain, ct.full_name, ct.title, ct.role_tier,
           ct.role_reason, ct.email, ct.verification_status, ct.verification_score, ct.email_source, ct.source_url,
           ct.provider_email_status, ct.linkedin_url, ct.email_allowed, ct.compliance_note, ct.lawful_basis,
           ct.collected_at, ct.verified_at, ct.updated_at
    FROM contacts ct JOIN companies c ON c.id = ct.company_id
    WHERE ct.updated_at >= ${since}::timestamptz AND (${opts.includeSuppressed ?? false} OR NOT ct.suppressed)
    ORDER BY ct.company_id, ct.role_tier NULLS LAST, ct.id
  `) as ContactExportRow[]
}

const TIER_LABEL: Record<number, string> = { 1: "1 · Procurement", 2: "2 · Technical", 3: "3 · Owner / exec", 9: "Other" }

/** Builds a fresh workbook from the database (no round-tripping, so formatting is always intact). */
export async function buildWorkbook(): Promise<Buffer> {
  const contacts = await contactRows()
  const companies = (await sql()`
    SELECT id, name, domain, country, status, contacts_found, agent_notes, last_error, last_enriched_at
    FROM companies ORDER BY id
  `) as Record<string, unknown>[]

  const wb = new ExcelJS.Workbook()
  wb.creator = "Procurement contact agent"
  wb.created = new Date()

  const ws = wb.addWorksheet("Contacts", { views: [{ state: "frozen", xSplit: 3, ySplit: 1 }] })
  ws.columns = [
    { header: "Company ID", key: "company_id", width: 11 },
    { header: "Company", key: "company", width: 30 },
    { header: "Name", key: "full_name", width: 24 },
    { header: "Title", key: "title", width: 30 },
    { header: "Role", key: "role", width: 18 },
    { header: "Email", key: "email", width: 34 },
    { header: "Verification", key: "verification_status", width: 13 },
    { header: "OK to cold email", key: "email_allowed", width: 10 },
    { header: "Country", key: "country", width: 15 },
    { header: "Why this person", key: "role_reason", width: 44 },
    { header: "Email source", key: "email_source", width: 12 },
    { header: "Source page", key: "source_url", width: 30 },
    { header: "Compliance note", key: "compliance_note", width: 50 },
    { header: "Lawful basis", key: "lawful_basis", width: 18 },
    { header: "Collected", key: "collected_at", width: 12 },
    { header: "Verified", key: "verified_at", width: 12 },
  ]
  for (const c of contacts) {
    const row = ws.addRow({
      ...c,
      role: TIER_LABEL[c.role_tier ?? 9] ?? "Other",
      email_allowed: c.email_allowed ? "Yes" : "No",
      collected_at: new Date(c.collected_at),
      verified_at: c.verified_at ? new Date(c.verified_at) : null,
    })
    row.getCell("email").value = { text: c.email, hyperlink: `mailto:${c.email}` }
    if (c.source_url) row.getCell("source_url").value = { text: c.source_url, hyperlink: c.source_url }
  }
  styleHeader(ws)
  ws.getColumn("collected_at").numFmt = "dd-mmm-yyyy"
  ws.getColumn("verified_at").numFmt = "dd-mmm-yyyy"
  ws.autoFilter = { from: "A1", to: { row: 1, column: ws.columnCount } }
  const last = Math.max(contacts.length + 1, 2)
  ws.addConditionalFormatting({
    ref: `G2:G${last}`,
    rules: [
      { type: "containsText", operator: "containsText", text: "valid", priority: 1, style: fill("FFC6EFCE") },
      { type: "containsText", operator: "containsText", text: "accept_all", priority: 2, style: fill("FFFFF2CC") },
      { type: "containsText", operator: "containsText", text: "unknown", priority: 3, style: fill("FFFFF2CC") },
    ],
  })
  ws.addConditionalFormatting({
    ref: `H2:H${last}`,
    rules: [{ type: "cellIs", operator: "equal", formulae: ['"No"'], priority: 4, style: fill("FFFFC7CE") }],
  })

  const cs = wb.addWorksheet("Companies", { views: [{ state: "frozen", ySplit: 1 }] })
  cs.columns = [
    { header: "Company ID", key: "id", width: 11 },
    { header: "Company", key: "name", width: 30 },
    { header: "Domain", key: "domain", width: 26 },
    { header: "Country", key: "country", width: 15 },
    { header: "Status", key: "status", width: 13 },
    { header: "Contacts", key: "contacts_found", width: 9 },
    { header: "Agent notes", key: "agent_notes", width: 70 },
    { header: "Last error", key: "last_error", width: 40 },
    { header: "Last run", key: "last_enriched_at", width: 13 },
  ]
  for (const c of companies) cs.addRow({ ...c, last_enriched_at: c.last_enriched_at ? new Date(String(c.last_enriched_at)) : null })
  cs.getColumn("last_enriched_at").numFmt = "dd-mmm-yyyy"
  styleHeader(cs)
  cs.autoFilter = { from: "A1", to: { row: 1, column: cs.columnCount } }

  const about = wb.addWorksheet("About this data")
  about.columns = [{ width: 28 }, { width: 110 }]
  const lines: [string, string][] = [
    ["Generated", new Date().toISOString()],
    ["Sources", "People databases (Apollo, Prospeo, Hunter) and the companies' own public websites. No LinkedIn scraping, no guessed addresses."],
    ["Verification", "valid = mailbox confirmed; accept_all = domain accepts any address (deliverable but unconfirmed); unknown = could not be checked."],
    ["Lawful basis", "Legitimate interest (B2B relevance to the person's role). Tell recipients where you got their address in the first email (GDPR Art. 14)."],
    ["Do not cold email", "Rows with 'OK to cold email = No' (Germany, Canada): use phone or trade fairs, or get consent first."],
    ["Opt-outs", "Mark unsubscribes in the agent app (Suppress) so the address is never collected or emailed again."],
    ["Retention", "Re-verify or delete contacts with no engagement after 12 months; delete on request within one month."],
  ]
  for (const [a, b] of lines) about.addRow([a, b]).getCell(1).font = { bold: true }
  about.getColumn(2).alignment = { wrapText: true, vertical: "top" }

  return Buffer.from(await wb.xlsx.writeBuffer())
}

function styleHeader(ws: ExcelJS.Worksheet) {
  const header = ws.getRow(1)
  header.font = { bold: true, color: { argb: "FFFFFFFF" } }
  header.fill = { type: "pattern", pattern: "solid", fgColor: { argb: GREEN } }
  header.height = 22
}

function fill(argb: string): Partial<ExcelJS.Style> {
  return { fill: { type: "pattern", pattern: "solid", bgColor: { argb } } }
}
