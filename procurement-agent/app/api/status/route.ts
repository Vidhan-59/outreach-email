import { NextResponse } from "next/server"
import { userRoute } from "@/lib/api"
import { sql } from "@/lib/db"
import { capabilities } from "@/lib/env"

export const GET = userRoute(async (_request, user) => {
  const stats = (await sql()`
    SELECT
      (SELECT count(*) FROM companies)::int AS companies,
      (SELECT count(*) FROM companies WHERE contacts_found > 0)::int AS companies_with_contacts,
      (SELECT count(*) FROM contacts WHERE NOT suppressed)::int AS contacts,
      (SELECT count(*) FROM contacts WHERE NOT suppressed AND verification_status = 'valid')::int AS verified,
      (SELECT COALESCE(sum(credits), 0) FROM credit_ledger)::float AS credits_spent
  `)[0]
  return NextResponse.json({ user, capabilities: capabilities(), stats })
})
