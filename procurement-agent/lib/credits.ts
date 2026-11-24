import { createHash } from "node:crypto"
import { sql } from "@/lib/db"
import { env } from "@/lib/env"

const CACHE_DAYS = 90

/** Estimated provider credits per operation (for caps and reporting, not billing). */
export const CREDIT_COST = {
  "apollo.search": 0,
  "apollo.reveal": 1,
  "prospeo.search": 1,
  "prospeo.reveal": 1,
  "hunter.domain_search": 1,
  "hunter.find": 1,
  "hunter.verify": 0.5,
} as const

export type Operation = keyof typeof CREDIT_COST

export interface SpendContext {
  jobId: number | null
  companyId: string
}

export class BudgetExceededError extends Error {
  override name = "BudgetExceededError"
}

function cacheKey(op: Operation, params: unknown) {
  return `${op}:${createHash("sha256").update(JSON.stringify(params)).digest("hex").slice(0, 32)}`
}

/**
 * Runs a provider call once per (operation, params) within 90 days. Cached
 * results cost nothing, which makes workflow retries and re-runs idempotent.
 * `charged(result)` says whether the call actually consumed credits.
 */
export async function cachedCall<T>(
  op: Operation,
  params: unknown,
  ctx: SpendContext,
  call: () => Promise<T>,
  charged: (result: T) => boolean = () => true,
): Promise<{ result: T; cached: boolean }> {
  const key = cacheKey(op, params)
  const hit = (await sql()`
    SELECT response FROM provider_cache
    WHERE cache_key = ${key} AND created_at > now() - make_interval(days => ${CACHE_DAYS})
  `) as { response: T }[]
  if (hit[0]) return { result: hit[0].response, cached: true }

  const cost = CREDIT_COST[op]
  if (cost > 0) await assertJobBudget(ctx, cost)

  const result = await call()
  const [provider, operation] = op.split(".") as [string, string]
  await sql()`
    INSERT INTO provider_cache (cache_key, provider, operation, response)
    VALUES (${key}, ${provider}, ${operation}, ${JSON.stringify(result)}::jsonb)
    ON CONFLICT (cache_key) DO UPDATE SET response = EXCLUDED.response, created_at = now()
  `
  if (cost > 0 && charged(result)) {
    await sql()`
      INSERT INTO credit_ledger (job_id, company_id, provider, operation, credits, cache_key)
      VALUES (${ctx.jobId}, ${ctx.companyId}, ${provider}, ${operation}, ${cost}, ${key})
    `
  }
  return { result, cached: false }
}

async function assertJobBudget(ctx: SpendContext, cost: number) {
  if (ctx.jobId === null) return
  const rows = (await sql()`SELECT COALESCE(SUM(credits), 0)::float AS spent FROM credit_ledger WHERE job_id = ${ctx.jobId}`) as {
    spent: number
  }[]
  const spent = rows[0]?.spent ?? 0
  if (spent + cost > env().MAX_CREDITS_PER_JOB) {
    throw new BudgetExceededError(
      `Job credit budget reached (${spent} of ${env().MAX_CREDITS_PER_JOB} estimated credits). Raise MAX_CREDITS_PER_JOB to continue.`,
    )
  }
}

export async function creditsForCompany(ctx: SpendContext): Promise<number> {
  const rows = (await sql()`
    SELECT COALESCE(SUM(credits), 0)::float AS spent FROM credit_ledger
    WHERE company_id = ${ctx.companyId} AND job_id IS NOT DISTINCT FROM ${ctx.jobId}
  `) as { spent: number }[]
  return rows[0]?.spent ?? 0
}
