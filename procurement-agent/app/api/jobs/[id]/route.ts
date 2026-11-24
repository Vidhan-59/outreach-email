import { NextResponse } from "next/server"
import { BadRequest, userRoute } from "@/lib/api"
import { audit, sql } from "@/lib/db"
import { jobProgress } from "@/lib/jobs"

type Ctx = { params: Promise<{ id: string }> }

export const GET = userRoute<Ctx>(async (_request, _user, { params }) => {
  const id = Number((await params).id)
  if (!Number.isInteger(id)) throw new BadRequest("Bad job id")
  const progress = await jobProgress(id)
  if (!progress) return NextResponse.json({ error: "Not found" }, { status: 404 })
  return NextResponse.json(progress)
})

/** { action: "cancel" }: remaining companies are skipped; ones already running finish. */
export const POST = userRoute<Ctx>(async (request, user, { params }) => {
  const id = Number((await params).id)
  const body = (await request.json().catch(() => ({}))) as { action?: string }
  if (body.action !== "cancel") throw new BadRequest("Unknown action")
  await sql()`UPDATE jobs SET status = 'cancelled' WHERE id = ${id} AND status IN ('queued', 'running')`
  await audit(user, "job.cancel", { jobId: id })
  return NextResponse.json({ ok: true })
})
