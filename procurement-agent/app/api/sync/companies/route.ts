import { NextResponse } from "next/server"
import * as z from "zod/v4"
import { BadRequest, syncRoute } from "@/lib/api"
import { audit } from "@/lib/db"
import { companyInput, upsertCompanies } from "@/lib/companies"

/** Local outreach dashboard → agent: push the company list (Bearer SYNC_API_TOKEN). */
export const POST = syncRoute(async (request) => {
  const parsed = z.object({ companies: z.array(companyInput).max(5000) }).safeParse(await request.json().catch(() => null))
  if (!parsed.success) throw new BadRequest("Expected { companies: [...] }")
  const result = await upsertCompanies(parsed.data.companies)
  await audit("sync", "companies.sync", result)
  return NextResponse.json(result)
})
