import { sql } from "@/lib/db"
import { runCompanyAgent } from "@/lib/agent"
import { runCompanyRules } from "@/lib/rules-agent"
import type { CompanyRow } from "@/lib/contacts-store"
import { enrichMode } from "@/lib/env"
import { creditsForCompany } from "@/lib/credits"
import { isDomainSuppressed } from "@/lib/compliance"
import { ProviderError } from "@/lib/http"

export const MAX_ATTEMPTS = 3

export type JobScope = "missing" | "selected" | "all"

/** Creates a job and its items. Returns the job id and the number of companies queued. */
export async function createJob(user: string, scope: JobScope, companyIds: string[] = []): Promise<{ jobId: number; total: number }> {
  const ids =
    scope === "selected"
      ? companyIds
      : scope === "all"
        ? ((await sql()`SELECT id FROM companies ORDER BY fit DESC NULLS LAST, id`) as { id: string }[]).map((r) => r.id)
        : (
            (await sql()`
              SELECT id FROM companies
              WHERE contacts_found = 0 AND status NOT IN ('running', 'queued')
              ORDER BY fit DESC NULLS LAST, id
            `) as { id: string }[]
          ).map((r) => r.id)
  if (!ids.length) return { jobId: 0, total: 0 }

  const rows = (await sql()`
    INSERT INTO jobs (created_by, options, total, status)
    VALUES (${user}, ${JSON.stringify({ scope, count: ids.length })}::jsonb, ${ids.length}, 'queued')
    RETURNING id
  `) as { id: string }[]
  const jobId = Number(rows[0]!.id)
  await sql()`
    INSERT INTO job_items (job_id, company_id)
    SELECT ${jobId}, c.id FROM companies c WHERE c.id = ANY(${ids}::text[])
    ON CONFLICT DO NOTHING
  `
  await sql()`UPDATE companies SET status = 'queued', updated_at = now() WHERE id = ANY(${ids}::text[])`
  return { jobId, total: ids.length }
}

export async function pendingCompanyIds(jobId: number): Promise<string[]> {
  await sql()`UPDATE jobs SET status = 'running', started_at = COALESCE(started_at, now()) WHERE id = ${jobId} AND status = 'queued'`
  const rows = (await sql()`
    SELECT ji.company_id FROM job_items ji JOIN companies c ON c.id = ji.company_id
    WHERE ji.job_id = ${jobId} AND ji.status IN ('pending', 'running')
    ORDER BY c.fit DESC NULLS LAST, c.id
  `) as { company_id: string }[]
  return rows.map((r) => r.company_id)
}

/**
 * Processes one company. Idempotent: finished items are skipped, provider
 * calls are cached, and contacts upsert. Throws only for transient errors so
 * the workflow step retries; gives up after MAX_ATTEMPTS.
 */
export async function processCompany(jobId: number, companyId: string): Promise<string> {
  const job = (await sql()`SELECT status FROM jobs WHERE id = ${jobId}`) as { status: string }[]
  const items = (await sql()`SELECT status, attempts FROM job_items WHERE job_id = ${jobId} AND company_id = ${companyId}`) as {
    status: string
    attempts: number
  }[]
  const item = items[0]
  if (!item || !["pending", "running"].includes(item.status)) return item?.status ?? "missing"
  if (job[0]?.status === "cancelled") {
    await finishItem(jobId, companyId, "skipped", { summary: "Job cancelled" })
    return "skipped"
  }

  const companies = (await sql()`
    SELECT id, name, domain, website, country, segment, industry, description, employees FROM companies WHERE id = ${companyId}
  `) as CompanyRow[]
  const company = companies[0]
  if (!company) {
    await finishItem(jobId, companyId, "failed", { error: "Company no longer exists" })
    return "failed"
  }
  if (!company.domain || (await isDomainSuppressed(company.domain))) {
    await finishItem(jobId, companyId, "skipped", { summary: company.domain ? "Domain is on the do-not-contact list" : "No website domain" })
    return "skipped"
  }

  const attempts = item.attempts + 1
  await sql()`
    UPDATE job_items SET status = 'running', attempts = ${attempts}, started_at = COALESCE(started_at, now()), error = NULL
    WHERE job_id = ${jobId} AND company_id = ${companyId}
  `
  await sql()`UPDATE companies SET status = 'running', updated_at = now() WHERE id = ${companyId}`

  const ctx = { jobId, companyId }
  try {
    const result = enrichMode() === "claude" ? await runCompanyAgent(company, ctx) : await runCompanyRules(company, ctx)
    const status = result.saved > 0 ? "done" : "no_contacts"
    await finishItem(jobId, companyId, status, {
      summary: result.summary,
      saved: result.saved,
      inputTokens: result.inputTokens,
      outputTokens: result.outputTokens,
      credits: await creditsForCompany(ctx),
    })
    return status
  } catch (err) {
    const transient = (err instanceof ProviderError && err.transient) || isAnthropicTransient(err)
    const message = err instanceof Error ? err.message : String(err)
    if (transient && attempts < MAX_ATTEMPTS) {
      await sql()`UPDATE job_items SET error = ${`Retrying: ${message}`.slice(0, 500)} WHERE job_id = ${jobId} AND company_id = ${companyId}`
      throw err // the workflow step retries with backoff
    }
    await finishItem(jobId, companyId, "failed", { error: message.slice(0, 500), credits: await creditsForCompany(ctx) })
    return "failed"
  }
}

function isAnthropicTransient(err: unknown) {
  const status = (err as { status?: number } | null)?.status
  return status === 429 || status === 529 || (typeof status === "number" && status >= 500)
}

async function finishItem(
  jobId: number,
  companyId: string,
  status: "done" | "no_contacts" | "failed" | "skipped",
  r: { summary?: string; error?: string; saved?: number; inputTokens?: number; outputTokens?: number; credits?: number },
) {
  await sql()`
    UPDATE job_items SET
      status = ${status}, summary = ${r.summary ?? null}, error = ${r.error ?? null},
      contacts_saved = ${r.saved ?? 0}, input_tokens = ${r.inputTokens ?? 0}, output_tokens = ${r.outputTokens ?? 0},
      credits_used = ${r.credits ?? 0}, finished_at = now()
    WHERE job_id = ${jobId} AND company_id = ${companyId}
  `
  await sql()`
    UPDATE companies SET
      status = ${status},
      contacts_found = (SELECT count(*) FROM contacts WHERE company_id = ${companyId} AND NOT suppressed),
      last_enriched_at = CASE WHEN ${status} IN ('done', 'no_contacts') THEN now() ELSE last_enriched_at END,
      last_error = ${r.error ?? null},
      updated_at = now()
    WHERE id = ${companyId}
  `
}

export async function finishJob(jobId: number) {
  await sql()`
    UPDATE jobs SET
      status = CASE WHEN status = 'cancelled' THEN 'cancelled' ELSE 'done' END,
      finished_at = now()
    WHERE id = ${jobId}
  `
  // Anything left pending (cancelled mid-run, or a step that gave up) goes back to a neutral state,
  // so the "missing" scope picks those companies up again next time.
  await sql()`
    UPDATE companies SET status = 'new', updated_at = now()
    WHERE id IN (SELECT company_id FROM job_items WHERE job_id = ${jobId} AND status IN ('pending', 'running'))
  `
  await sql()`
    UPDATE job_items SET
      status = CASE WHEN (SELECT status FROM jobs WHERE id = ${jobId}) = 'cancelled' THEN 'skipped' ELSE 'failed' END,
      error = COALESCE(error, 'Did not finish'), finished_at = now()
    WHERE job_id = ${jobId} AND status IN ('pending', 'running')
  `
}

/** Cancels a job: companies not started yet are skipped and released at once; running ones finish. */
export async function cancelJob(jobId: number) {
  const rows = (await sql()`
    UPDATE jobs SET status = 'cancelled', finished_at = COALESCE(finished_at, now())
    WHERE id = ${jobId} AND status IN ('queued', 'running') RETURNING id
  `) as unknown[]
  if (!rows.length) return false
  await sql()`
    UPDATE companies SET status = 'new', updated_at = now()
    WHERE id IN (SELECT company_id FROM job_items WHERE job_id = ${jobId} AND status = 'pending')
  `
  await sql()`
    UPDATE job_items SET status = 'skipped', summary = 'Job cancelled', finished_at = now()
    WHERE job_id = ${jobId} AND status = 'pending'
  `
  return true
}

export async function jobProgress(jobId: number) {
  const job = (await sql()`SELECT * FROM jobs WHERE id = ${jobId}`)[0]
  if (!job) return null
  const counts = (await sql()`
    SELECT status, count(*)::int AS n, COALESCE(sum(contacts_saved), 0)::int AS contacts,
           COALESCE(sum(credits_used), 0)::float AS credits,
           COALESCE(sum(input_tokens), 0)::bigint AS input_tokens, COALESCE(sum(output_tokens), 0)::bigint AS output_tokens
    FROM job_items WHERE job_id = ${jobId} GROUP BY status
  `) as { status: string; n: number; contacts: number; credits: number; input_tokens: string; output_tokens: string }[]
  const items = await sql()`
    SELECT ji.company_id, c.name, c.country, ji.status, ji.attempts, ji.contacts_saved, ji.credits_used::float AS credits,
           ji.summary, ji.error, ji.finished_at
    FROM job_items ji JOIN companies c ON c.id = ji.company_id
    WHERE ji.job_id = ${jobId}
    ORDER BY ji.finished_at DESC NULLS FIRST, c.id
  `
  return { job, counts, items }
}
