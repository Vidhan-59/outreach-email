import { NextResponse } from "next/server"
import { BadRequest, userRoute } from "@/lib/api"
import { audit, sql } from "@/lib/db"
import { suppress } from "@/lib/compliance"

type Ctx = { params: Promise<{ id: string }> }

async function load(id: string) {
  if (!/^\d+$/.test(id)) throw new BadRequest("Bad contact id")
  const rows = (await sql()`SELECT id, email, company_id FROM contacts WHERE id = ${id}`) as { id: string; email: string; company_id: string }[]
  return rows[0]
}

/** Opt-out: keep the row (marked suppressed) and add the address to the permanent do-not-contact list. */
export const PATCH = userRoute<Ctx>(async (request, user, { params }) => {
  const contact = await load((await params).id)
  if (!contact) return NextResponse.json({ error: "Not found" }, { status: 404 })
  const body = (await request.json().catch(() => ({}))) as { suppressed?: boolean; reason?: string }
  if (body.suppressed !== true) throw new BadRequest("Only { suppressed: true } is supported")
  await suppress(contact.email, "email", body.reason ?? "opt-out")
  await sql()`UPDATE contacts SET suppressed = TRUE, updated_at = now() WHERE id = ${contact.id}`
  await sql()`
    UPDATE companies SET contacts_found = (SELECT count(*) FROM contacts WHERE company_id = ${contact.company_id} AND NOT suppressed)
    WHERE id = ${contact.company_id}
  `
  await audit(user, "contact.suppress", { id: contact.id })
  return NextResponse.json({ ok: true })
})

/** Erasure request: delete the personal data but keep the address suppressed so it is never collected again. */
export const DELETE = userRoute<Ctx>(async (_request, user, { params }) => {
  const contact = await load((await params).id)
  if (!contact) return NextResponse.json({ error: "Not found" }, { status: 404 })
  await suppress(contact.email, "email", "erasure request")
  await sql()`DELETE FROM contacts WHERE id = ${contact.id}`
  await sql()`
    UPDATE companies SET contacts_found = (SELECT count(*) FROM contacts WHERE company_id = ${contact.company_id} AND NOT suppressed)
    WHERE id = ${contact.company_id}
  `
  await audit(user, "contact.erase", { id: contact.id })
  return NextResponse.json({ ok: true })
})
