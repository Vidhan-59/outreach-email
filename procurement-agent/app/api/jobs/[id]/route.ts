import { NextResponse } from "next/server"
import { BadRequest, userRoute } from "@/lib/api"
import { audit } from "@/lib/db"
import { cancelJob, jobProgress } from "@/lib/jobs"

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
  if (!Number.isInteger(id)) throw new BadRequest("Bad job id")
  const body = (await request.json().catch(() => ({}))) as { action?: string }
  if (body.action !== "cancel") throw new BadRequest("Unknown action")
  const cancelled = await cancelJob(id)
  await audit(user, "job.cancel", { jobId: id, cancelled })
  return NextResponse.json({ ok: true, cancelled })
})
