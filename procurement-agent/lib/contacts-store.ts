import { env } from "@/lib/env"
import { sql } from "@/lib/db"
import { BudgetExceededError, cachedCall, type SpendContext } from "@/lib/credits"
import { roleTier } from "@/lib/roles"
import { belongsToDomain, countryRule, isFreeMail, isSuppressed } from "@/lib/compliance"
import { hunterVerifyEmail } from "@/lib/providers/hunter"
import { ProviderError } from "@/lib/http"

export interface CompanyRow {
  id: string
  name: string
  domain: string
  website: string | null
  country: string | null
  segment: string | null
  industry: string | null
  description: string | null
  employees: number | null
}

export interface AgentResult {
  saved: number
  summary: string
  inputTokens: number
  outputTokens: number
  stopReason: string | null
}

/** Where an email address came from. Only addresses recorded as evidence can be saved. */
export interface Evidence {
  email: string
  source: "apollo" | "prospeo" | "hunter" | "website"
  sourceUrl: string | null
  personId: string | null
  providerStatus: string | null
  firstName: string | null
  lastName: string | null
  fullName: string | null
  title: string | null
  seniority: string | null
  department: string | null
  linkedin: string | null
}

export interface ContactPick {
  email: string
  full_name?: string
  title?: string
  why: string
}

export type SaveOutcome = { email: string; saved: boolean; reason?: string; verification?: string }

/**
 * The single gate every contact passes through, whichever mode found it:
 * evidence from this run, company domain only, not suppressed, mailbox verified.
 */
export async function saveContacts(
  company: CompanyRow,
  ctx: SpendContext,
  evidence: Map<string, Evidence>,
  picks: ContactPick[],
  summary: string | ((saved: number, results: SaveOutcome[]) => string),
): Promise<{ saved: number; results: SaveOutcome[]; summary: string }> {
  const domain = company.domain.toLowerCase()
  const rule = countryRule(company.country)
  const results: SaveOutcome[] = []
  for (const c of picks.slice(0, env().MAX_CONTACTS_PER_COMPANY)) {
    const email = c.email.trim().toLowerCase()
    const ev = evidence.get(email)
    if (!ev) {
      results.push({ email, saved: false, reason: "not returned by any tool or source in this run" })
      continue
    }
    if (!belongsToDomain(email, domain) || isFreeMail(email)) {
      results.push({ email, saved: false, reason: "not a work address at the company's domain" })
      continue
    }
    if (await isSuppressed(email)) {
      results.push({ email, saved: false, reason: "on the do-not-contact list" })
      continue
    }
    const verification = await verify(ev, ctx)
    if (verification.status === "invalid" || verification.status === "disposable") {
      results.push({ email, saved: false, reason: `email verification: ${verification.status}` })
      continue
    }
    const title = ev.title ?? c.title ?? null
    const tier = roleTier(title, company.employees)
    const fullName = ev.fullName ?? c.full_name ?? ([ev.firstName, ev.lastName].filter(Boolean).join(" ") || null)
    await sql()`
      INSERT INTO contacts (
        company_id, full_name, first_name, last_name, title, seniority, department, role_tier, role_reason,
        email, email_source, source_url, provider_person_id, provider_email_status, verification_status,
        verification_score, verified_at, linkedin_url, email_allowed, compliance_note, job_id
      ) VALUES (
        ${company.id}, ${fullName}, ${ev.firstName}, ${ev.lastName}, ${title}, ${ev.seniority}, ${ev.department},
        ${tier.tier}, ${c.why}, ${email}, ${ev.source}, ${ev.sourceUrl}, ${ev.personId}, ${ev.providerStatus},
        ${verification.status}, ${verification.score}, ${verification.checkedAt}, ${ev.linkedin},
        ${rule.emailAllowed}, ${rule.note}, ${ctx.jobId}
      )
      ON CONFLICT (company_id, email) DO UPDATE SET
        full_name = EXCLUDED.full_name, title = EXCLUDED.title, role_tier = EXCLUDED.role_tier,
        role_reason = EXCLUDED.role_reason, verification_status = EXCLUDED.verification_status,
        verification_score = EXCLUDED.verification_score, verified_at = EXCLUDED.verified_at,
        email_allowed = EXCLUDED.email_allowed, compliance_note = EXCLUDED.compliance_note,
        job_id = EXCLUDED.job_id, updated_at = now()
    `
    results.push({ email, saved: true, verification: verification.status })
  }
  const saved = results.filter((r) => r.saved).length
  const notes = (typeof summary === "function" ? summary(saved, results) : summary).slice(0, 500)
  await sql()`UPDATE companies SET agent_notes = ${notes}, updated_at = now() WHERE id = ${company.id}`
  return { saved, results, summary: notes }
}

/** Provider "verified" is trusted unless VERIFY_ALL_EMAILS; otherwise Hunter checks the mailbox. */
async function verify(ev: Evidence, ctx: SpendContext): Promise<{ status: string; score: number | null; checkedAt: string | null }> {
  const cfg = env()
  const providerVerified = /^(verified|valid)$/i.test(ev.providerStatus ?? "")
  if (providerVerified && !cfg.VERIFY_ALL_EMAILS) return { status: "valid", score: null, checkedAt: new Date().toISOString() }
  if (!cfg.HUNTER_API_KEY) return { status: providerVerified ? "valid" : "not_checked", score: null, checkedAt: null }
  try {
    const { result } = await cachedCall("hunter.verify", { email: ev.email }, ctx, () => hunterVerifyEmail(ev.email))
    return { status: result.status, score: result.score, checkedAt: new Date().toISOString() }
  } catch (err) {
    if (err instanceof ProviderError && !err.transient) return { status: "not_checked", score: null, checkedAt: null }
    // Out of job budget: keep the already-paid reveal and save it unverified rather than losing it.
    if (err instanceof BudgetExceededError) return { status: "not_checked", score: null, checkedAt: null }
    throw err
  }
}
