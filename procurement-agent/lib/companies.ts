import ExcelJS from "exceljs"
import * as z from "zod/v4"
import { sql } from "@/lib/db"

export const companyInput = z.object({
  id: z.string().trim().min(1).max(40).optional(),
  name: z.string().trim().min(1).max(200),
  website: z.string().trim().max(300).optional().nullable(),
  domain: z.string().trim().max(200).optional().nullable(),
  country: z.string().trim().max(80).optional().nullable(),
  segment: z.string().trim().max(200).optional().nullable(),
  industry: z.string().trim().max(200).optional().nullable(),
  description: z.string().trim().max(2000).optional().nullable(),
  fit: z.coerce.number().int().min(0).max(10).optional().nullable(),
  employees: z.coerce.number().int().min(0).optional().nullable(),
})
export type CompanyInput = z.infer<typeof companyInput>

export function domainFrom(websiteOrDomain: string | null | undefined): string | null {
  if (!websiteOrDomain) return null
  let v = websiteOrDomain.trim().toLowerCase()
  if (!v) return null
  if (!/^https?:\/\//.test(v)) v = `http://${v}`
  try {
    const host = new URL(v).hostname.replace(/^www\./, "")
    return /^[a-z0-9.-]+\.[a-z]{2,}$/.test(host) ? host : null
  } catch {
    return null
  }
}

/** Inserts or updates companies by id (ids default to "D-<domain>"). Returns how many were written. */
export async function upsertCompanies(list: CompanyInput[]): Promise<{ written: number; skipped: number }> {
  const rows = list
    .map((c) => {
      const domain = domainFrom(c.domain) ?? domainFrom(c.website)
      if (!domain) return null
      return {
        id: c.id ?? `D-${domain}`,
        name: c.name,
        domain,
        website: c.website ?? `https://${domain}`,
        country: c.country ?? null,
        segment: c.segment ?? null,
        industry: c.industry ?? null,
        description: c.description ?? null,
        fit: c.fit ?? null,
        employees: c.employees ?? null,
      }
    })
    .filter((r): r is NonNullable<typeof r> => r !== null)
  // Last occurrence of an id wins.
  const unique = [...new Map(rows.map((r) => [r.id, r])).values()]
  if (unique.length) {
    const col = <K extends keyof (typeof unique)[number]>(k: K) => unique.map((r) => r[k])
    await sql()`
      INSERT INTO companies (id, name, domain, website, country, segment, industry, description, fit, employees)
      SELECT * FROM unnest(
        ${col("id")}::text[], ${col("name")}::text[], ${col("domain")}::text[], ${col("website")}::text[],
        ${col("country")}::text[], ${col("segment")}::text[], ${col("industry")}::text[], ${col("description")}::text[],
        ${col("fit")}::int[], ${col("employees")}::int[]
      )
      ON CONFLICT (id) DO UPDATE SET
        name = EXCLUDED.name, domain = EXCLUDED.domain, website = EXCLUDED.website, country = EXCLUDED.country,
        segment = EXCLUDED.segment, industry = EXCLUDED.industry, description = EXCLUDED.description,
        fit = EXCLUDED.fit, employees = EXCLUDED.employees, updated_at = now()
    `
  }
  return { written: unique.length, skipped: list.length - unique.length }
}

/* --------------------------------------------------------------- parsing */

const HEADER_ALIASES: Record<keyof CompanyInput, string[]> = {
  id: ["id", "company id", "lead id"],
  name: ["company", "company name", "name", "organization", "organisation"],
  website: ["website", "url", "company website", "web"],
  domain: ["domain", "company domain"],
  country: ["country", "company country"],
  segment: ["segment", "list", "lists"],
  industry: ["industry"],
  description: ["company description", "description", "short description"],
  fit: ["fit (1-5)", "fit", "score"],
  employees: ["employees", "# employees", "employee count", "headcount"],
}

function mapHeaders(headers: string[]) {
  const norm = headers.map((h) => h.trim().toLowerCase())
  const map: Partial<Record<keyof CompanyInput, number>> = {}
  for (const [field, aliases] of Object.entries(HEADER_ALIASES) as [keyof CompanyInput, string[]][]) {
    const i = norm.findIndex((h) => aliases.includes(h))
    if (i >= 0) map[field] = i
  }
  return map
}

function rowsToCompanies(headers: string[], rows: unknown[][]): CompanyInput[] {
  const map = mapHeaders(headers)
  if (map.name === undefined || (map.website === undefined && map.domain === undefined)) {
    throw new Error("Couldn't find the columns: need a Company (or Name) column and a Website (or Domain) column.")
  }
  const out: CompanyInput[] = []
  for (const row of rows) {
    const get = (f: keyof CompanyInput) => {
      const i = map[f]
      if (i === undefined) return undefined
      const v = row[i]
      if (v === null || v === undefined || v === "") return undefined
      return typeof v === "object" && v && "text" in v ? String((v as { text: unknown }).text) : String(v)
    }
    const parsed = companyInput.safeParse(Object.fromEntries((Object.keys(HEADER_ALIASES) as (keyof CompanyInput)[]).map((f) => [f, get(f)])))
    if (parsed.success) out.push(parsed.data)
  }
  return out
}

/** Reads the outreach workbook ("Mailing List" sheet) or any sheet with Company + Website columns. */
export async function parseWorkbook(buffer: ArrayBuffer): Promise<CompanyInput[]> {
  const wb = new ExcelJS.Workbook()
  await wb.xlsx.load(buffer)
  const preferred = wb.getWorksheet("Mailing List")
  const sheets = preferred ? [preferred, ...wb.worksheets.filter((s) => s !== preferred)] : wb.worksheets
  for (const ws of sheets) {
    const headerRow = ws.getRow(1)
    const headers: string[] = []
    headerRow.eachCell({ includeEmpty: true }, (cell, col) => (headers[col - 1] = String(cell.text ?? "")))
    const map = mapHeaders(headers)
    if (map.name === undefined || (map.website === undefined && map.domain === undefined)) continue
    const rows: unknown[][] = []
    ws.eachRow((row, n) => {
      if (n === 1) return
      const values: unknown[] = []
      row.eachCell({ includeEmpty: true }, (cell, col) => {
        const v = cell.value
        values[col - 1] = v && typeof v === "object" && "hyperlink" in v ? (v as { text?: unknown }).text : v
      })
      rows.push(values)
    })
    return rowsToCompanies(headers, rows)
  }
  throw new Error("No sheet with Company and Website columns was found in the workbook.")
}

export function parseCsv(text: string): CompanyInput[] {
  const records: string[][] = []
  let field = ""
  let record: string[] = []
  let quoted = false
  const src = text.replace(/^﻿/, "")
  for (let i = 0; i < src.length; i++) {
    const ch = src[i]!
    if (quoted) {
      if (ch === '"' && src[i + 1] === '"') {
        field += '"'
        i++
      } else if (ch === '"') quoted = false
      else field += ch
    } else if (ch === '"') quoted = true
    else if (ch === ",") {
      record.push(field)
      field = ""
    } else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && src[i + 1] === "\n") i++
      record.push(field)
      records.push(record)
      record = []
      field = ""
    } else field += ch
  }
  if (field || record.length) {
    record.push(field)
    records.push(record)
  }
  const [headers, ...rows] = records.filter((r) => r.some((c) => c.trim()))
  if (!headers) return []
  return rowsToCompanies(headers, rows)
}
