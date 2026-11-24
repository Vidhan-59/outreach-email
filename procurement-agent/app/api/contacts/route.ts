import { NextResponse } from "next/server"
import { userRoute } from "@/lib/api"
import { sql } from "@/lib/db"

export const GET = userRoute(async () => {
  const contacts = await sql()`
    SELECT ct.id::text, ct.company_id, c.name AS company, c.country, ct.full_name, ct.title, ct.role_tier, ct.role_reason,
           ct.email, ct.email_source, ct.verification_status, ct.email_allowed, ct.suppressed, ct.source_url, ct.collected_at
    FROM contacts ct JOIN companies c ON c.id = ct.company_id
    ORDER BY ct.collected_at DESC
    LIMIT 2000
  `
  return NextResponse.json({ contacts })
})
