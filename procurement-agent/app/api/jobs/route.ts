import { NextResponse } from "next/server"
import { start } from "workflow/api"
import * as z from "zod/v4"
import { BadRequest, userRoute } from "@/lib/api"
import { audit, sql } from "@/lib/db"
import { capabilities, env } from "@/lib/env"
import { createJob } from "@/lib/jobs"
import { enrichCompaniesWorkflow } from "@/workflows/enrich"

export const GET = userRoute(async () => {
  const jobs = await sql()`
    SELECT j.id, j.status, j.created_by, j.total, j.created_at, j.started_at, j.finished_at, j.error,
           count(*) FILTER (WHERE ji.status IN ('done', 'no_contacts', 'failed', 'skipped'))::int AS finished,
           COALESCE(sum(ji.contacts_saved), 0)::int AS contacts,
           COALESCE(sum(ji.credits_used), 0)::float AS credits
    FROM jobs j LEFT JOIN job_items ji ON ji.job_id = j.id
    GROUP BY j.id ORDER BY j.id DESC LIMIT 20
  `
  return NextResponse.json({ jobs })
})

const body = z.object({
  scope: z.enum(["missing", "selected", "all"]),
  companyIds: z.array(z.string().max(40)).max(2000).optional(),
})

export const POST = userRoute(async (request, user) => {
  const parsed = body.safeParse(await request.json().catch(() => null))
  if (!parsed.success) throw new BadRequest("Expected { scope: 'missing' | 'selected' | 'all', companyIds? }")
  const caps = capabilities()
  if (caps.mode === "claude" && !caps.claude) throw new BadRequest("ENRICH_MODE is claude but ANTHROPIC_API_KEY is not set")
  if (!caps.apollo && !caps.prospeo && !caps.hunter) throw new BadRequest("Add at least one data provider key (Apollo, Prospeo or Hunter)")
  const running = (await sql()`SELECT id FROM jobs WHERE status IN ('queued', 'running') LIMIT 1`) as { id: string }[]
  if (running[0]) throw new BadRequest(`Job #${running[0].id} is still running. Wait for it or cancel it first.`)

  const { jobId, total } = await createJob(user, parsed.data.scope, parsed.data.companyIds).catch((err) => {
    // jobs_one_active_idx: another job was started between the check above and this insert.
    if ((err as { code?: string } | null)?.code === "23505") throw new BadRequest("Another job has just started. Wait for it or cancel it first.")
    throw err
  })
  if (!jobId) throw new BadRequest("No companies match: nothing to do.")
  try {
    const run = await start(enrichCompaniesWorkflow, [jobId, env().COMPANY_CONCURRENCY])
    await sql()`UPDATE jobs SET workflow_run_id = ${run.runId} WHERE id = ${jobId}`
  } catch (err) {
    await sql()`UPDATE jobs SET status = 'failed', error = ${String((err as Error).message).slice(0, 500)}, finished_at = now() WHERE id = ${jobId}`
    await sql()`UPDATE companies SET status = 'new' WHERE id IN (SELECT company_id FROM job_items WHERE job_id = ${jobId})`
    throw err
  }
  await audit(user, "job.start", { jobId, total, scope: parsed.data.scope })
  return NextResponse.json({ jobId, total })
})
