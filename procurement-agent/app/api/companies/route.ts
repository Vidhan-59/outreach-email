import { NextResponse } from "next/server"
import { BadRequest, userRoute } from "@/lib/api"
import { audit, sql } from "@/lib/db"
import { companyInput, parseCsv, parseWorkbook, upsertCompanies } from "@/lib/companies"
import * as z from "zod/v4"

export const GET = userRoute(async () => {
  const companies = await sql()`
    SELECT id, name, domain, country, segment, fit, employees, status, contacts_found, agent_notes, last_error, last_enriched_at
    FROM companies ORDER BY fit DESC NULLS LAST, id
  `
  return NextResponse.json({ companies })
})

const MAX_UPLOAD = 4 * 1024 * 1024

/** Import companies from an .xlsx / .csv upload (multipart) or a JSON list. */
export const POST = userRoute(async (request, user) => {
  const type = request.headers.get("content-type") ?? ""
  let list
  if (type.includes("multipart/form-data")) {
    const form = await request.formData()
    const file = form.get("file")
    if (!(file instanceof File)) throw new BadRequest("Attach a file in the 'file' field")
    if (file.size > MAX_UPLOAD) throw new BadRequest("File is larger than 4 MB")
    const name = file.name.toLowerCase()
    try {
      if (name.endsWith(".xlsx")) list = await parseWorkbook(await file.arrayBuffer())
      else if (name.endsWith(".csv")) list = parseCsv(await file.text())
      else throw new BadRequest("Upload an .xlsx or .csv file")
    } catch (err) {
      if (err instanceof BadRequest) throw err
      throw new BadRequest(err instanceof Error ? err.message : "Could not read the file")
    }
  } else {
    const body = await request.json().catch(() => null)
    const parsed = z.object({ companies: z.array(companyInput).max(5000) }).safeParse(body)
    if (!parsed.success) throw new BadRequest("Expected { companies: [...] }")
    list = parsed.data.companies
  }
  const result = await upsertCompanies(list)
  await audit(user, "companies.import", result)
  return NextResponse.json(result)
})
