import { FatalError } from "workflow"

/**
 * Durable job: one step per company, a few companies in parallel. Each step is
 * retried by Vercel Workflow on transient failures (rate limits, outages); the
 * step itself is idempotent, so a retry never pays a provider twice.
 *
 * Workflow functions only orchestrate: all I/O happens inside "use step" functions.
 */
export async function enrichCompaniesWorkflow(jobId: number, concurrency: number) {
  "use workflow"

  let companyIds: string[] = []
  try {
    companyIds = await loadPendingCompanies(jobId)
    for (let i = 0; i < companyIds.length; i += concurrency) {
      const batch = companyIds.slice(i, i + concurrency)
      // allSettled: one company that keeps failing must not stop the rest of the job.
      await Promise.allSettled(batch.map((companyId) => enrichCompany(jobId, companyId)))
    }
  } finally {
    // Always close the job, or it stays "running" and blocks every new job.
    await completeJob(jobId)
  }
  return { jobId, companies: companyIds.length }
}

async function loadPendingCompanies(jobId: number) {
  "use step"
  const { pendingCompanyIds } = await import("@/lib/jobs")
  return pendingCompanyIds(jobId)
}

async function enrichCompany(jobId: number, companyId: string) {
  "use step"
  const { processCompany } = await import("@/lib/jobs")
  try {
    return await processCompany(jobId, companyId)
  } catch (err) {
    // processCompany only throws for transient problems it wants retried.
    if (err instanceof Error && /Configuration error/.test(err.message)) throw new FatalError(err.message)
    throw err
  }
}

async function completeJob(jobId: number) {
  "use step"
  const { finishJob } = await import("@/lib/jobs")
  await finishJob(jobId)
}
