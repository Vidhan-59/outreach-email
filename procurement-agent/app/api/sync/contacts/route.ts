import { NextResponse } from "next/server"
import { syncRoute } from "@/lib/api"
import { sql } from "@/lib/db"
import { contactRows } from "@/lib/excel"

/**
 * Agent → local outreach dashboard: contacts (not suppressed), plus the hashes
 * of suppressed emails so the local workbook can drop them too.
 */
export const GET = syncRoute(async (request) => {
  const since = new URL(request.url).searchParams.get("since")
  const contacts = await contactRows({ since })
  const suppressed = (await sql()`SELECT value_hash FROM suppression WHERE kind = 'email'`) as { value_hash: string }[]
  return NextResponse.json({
    generatedAt: new Date().toISOString(),
    contacts,
    suppressedEmailHashes: suppressed.map((s) => s.value_hash),
  })
})
