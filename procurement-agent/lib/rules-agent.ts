import { env } from "@/lib/env"
import { cachedCall, type SpendContext } from "@/lib/credits"
import { roleTier, TARGET_SENIORITIES, TARGET_TITLES } from "@/lib/roles"
import { belongsToDomain } from "@/lib/compliance"
import { ProviderError } from "@/lib/http"
import { apolloRevealEmail, apolloSearchPeople } from "@/lib/providers/apollo"
import { prospeoRevealEmail, prospeoSearchPeople } from "@/lib/providers/prospeo"
import { hunterDomainSearch } from "@/lib/providers/hunter"
import { saveContacts, type AgentResult, type CompanyRow, type ContactPick, type Evidence } from "@/lib/contacts-store"

/**
 * Rule-based enrichment: no language model, no Anthropic key. The same
 * providers, caps, cache and save gate as the Claude agent, in a fixed order:
 *
 *   1. Apollo people search (free) by buyer titles, then by seniority
 *   2. reveal emails for the best-ranked people (procurement > technical > owner)
 *   3. Prospeo search + reveal if still short
 *   4. Hunter domain search if still short (emails come back directly)
 *   5. save the best few through saveContacts (verified, domain-checked, suppression-checked)
 */

// Lower is better. Procurement heads and directors before C-level at bigger companies.
const SENIORITY_RANK: Record<string, number> = {
  head: 0, director: 1, vp: 2, manager: 3, owner: 4, founder: 4, c_suite: 4, executive: 4, partner: 5, senior: 6, entry: 8, junior: 8,
}
const rankOf = (s: string | null | undefined) => SENIORITY_RANK[(s ?? "").toLowerCase()] ?? 7

interface Candidate {
  source: "apollo" | "prospeo"
  id: string
  name: string | null
  title: string | null
  seniority: string | null
  tier: number
  hasEmail: boolean | null
}

const byFit = (a: { tier: number; seniority: string | null }, b: { tier: number; seniority: string | null }) =>
  a.tier - b.tier || rankOf(a.seniority) - rankOf(b.seniority)

export async function runCompanyRules(company: CompanyRow, ctx: SpendContext): Promise<AgentResult> {
  const cfg = env()
  const domain = company.domain.toLowerCase()
  const maxContacts = cfg.MAX_CONTACTS_PER_COMPANY
  const maxReveals = cfg.MAX_REVEALS_PER_COMPANY
  const evidence = new Map<string, Evidence>()
  const notes = new Set<string>()
  let reveals = 0
  let budgetHit = false

  const record = (e: Evidence) => {
    const key = e.email.toLowerCase()
    if (!evidence.has(key)) evidence.set(key, { ...e, email: key })
  }
  /** Buyer-relevant addresses found so far (tier 1-3). */
  const goodCount = () => [...evidence.values()].filter((e) => roleTier(e.title, company.employees).tier <= 3).length
  const enough = () => goodCount() >= maxContacts

  /** Non-transient provider problems are noted and skipped; rate limits/outages rethrow so the step retries. */
  const soft = async <T>(label: string, fn: () => Promise<T>): Promise<T | null> => {
    try {
      return await fn()
    } catch (err) {
      if (err instanceof Error && err.name === "BudgetExceededError") {
        budgetHit = true
        notes.add("job credit budget reached")
        return null
      }
      if (err instanceof ProviderError) {
        if (err.transient) throw err
        notes.add(err.status === 401 || err.status === 403 ? `${label}: key or plan rejected (${err.status})` : `${label}: error ${err.status}`)
        return null
      }
      throw err
    }
  }

  const revealFrom = async (candidates: Candidate[]) => {
    for (const c of candidates.filter((c) => c.tier <= 3 && c.hasEmail !== false).sort(byFit)) {
      if (enough() || reveals >= maxReveals || budgetHit) return
      reveals++
      if (c.source === "apollo") {
        const r = await soft("Apollo reveal", () =>
          cachedCall("apollo.reveal", { id: c.id }, ctx, () => apolloRevealEmail(c.id), (x) => x.found),
        )
        const p = r?.result
        if (!p?.email) continue
        if (!belongsToDomain(p.email, domain)) continue // an address at another company is ignored
        record({
          email: p.email, source: "apollo", sourceUrl: null, personId: c.id, providerStatus: p.email_status,
          firstName: p.first_name, lastName: p.last_name, fullName: p.name ?? c.name, title: p.title ?? c.title,
          seniority: p.seniority ?? c.seniority, department: p.departments[0] ?? null, linkedin: p.linkedin_url,
        })
      } else {
        const r = await soft("Prospeo reveal", () =>
          cachedCall("prospeo.reveal", { id: c.id }, ctx, () => prospeoRevealEmail(c.id), (x) => x.found),
        )
        const p = r?.result
        if (!p?.email || !belongsToDomain(p.email, domain)) continue
        record({
          email: p.email, source: "prospeo", sourceUrl: null, personId: c.id, providerStatus: p.email_status,
          firstName: p.first_name, lastName: p.last_name, fullName: p.full_name ?? c.name, title: p.title ?? c.title,
          seniority: c.seniority, department: null, linkedin: p.linkedin_url,
        })
      }
    }
  }

  /* 1-2. Apollo: free search, paid reveal */
  if (cfg.APOLLO_API_KEY) {
    const found = new Map<string, Candidate>()
    const search = async (params: { domain: string; titles: string[]; seniorities: string[]; page: number }) => {
      const r = await soft("Apollo search", () =>
        cachedCall("apollo.search", params, ctx, () => apolloSearchPeople(domain, params), () => false),
      )
      for (const p of r?.result.people ?? []) {
        found.set(p.id, {
          source: "apollo", id: p.id, name: [p.first_name, p.last_name].filter(Boolean).join(" ") || null,
          title: p.title, seniority: p.seniority, tier: roleTier(p.title, company.employees).tier, hasEmail: p.has_email,
        })
      }
    }
    await search({ domain, titles: TARGET_TITLES, seniorities: [], page: 1 })
    const rejected = [...notes].some((n) => n.startsWith("Apollo search: key or plan rejected"))
    if (!rejected && [...found.values()].filter((c) => c.tier <= 3).length < maxContacts)
      await search({ domain, titles: [], seniorities: TARGET_SENIORITIES, page: 1 })
    notes.add(`Apollo: ${found.size} people`)
    await revealFrom([...found.values()])
  }

  /* 3. Prospeo fallback */
  if (!enough() && !budgetHit && reveals < maxReveals && cfg.PROSPEO_API_KEY) {
    const params = { domain, titles: TARGET_TITLES, page: 1 }
    const r = await soft("Prospeo search", () =>
      cachedCall("prospeo.search", params, ctx, () => prospeoSearchPeople(domain, params), (x) => x.people.length > 0),
    )
    const people = r?.result.people ?? []
    notes.add(`Prospeo: ${people.length} people`)
    await revealFrom(
      people.map((p) => ({
        source: "prospeo" as const, id: p.id, name: p.full_name, title: p.title, seniority: p.seniority,
        tier: roleTier(p.title, company.employees).tier, hasEmail: null,
      })),
    )
  }

  /* 4. Hunter domain search: public work emails with positions */
  if (!enough() && !budgetHit && cfg.HUNTER_API_KEY) {
    const params = { domain, seniority: [] as string[], department: [] as string[] }
    const r = await soft("Hunter domain search", () =>
      cachedCall("hunter.domain_search", params, ctx, () => hunterDomainSearch(domain, params), (x) => x.people.length > 0),
    )
    const people = r?.result.people ?? []
    notes.add(`Hunter: ${people.length} emails`)
    for (const p of people) {
      if (!belongsToDomain(p.email, domain)) continue
      record({
        email: p.email, source: "hunter", sourceUrl: p.source_url, personId: null, providerStatus: p.verification_status,
        firstName: p.first_name, lastName: p.last_name, fullName: [p.first_name, p.last_name].filter(Boolean).join(" ") || null,
        title: p.position, seniority: p.seniority, department: p.department, linkedin: p.linkedin,
      })
    }
  }

  /* 5. Pick and save the best buyer contacts */
  const picks: ContactPick[] = [...evidence.values()]
    .map((e) => ({ e, ...roleTier(e.title, company.employees) }))
    .filter((x) => x.tier <= 3)
    .sort((a, b) => a.tier - b.tier || rankOf(a.e.seniority) - rankOf(b.e.seniority))
    .slice(0, maxContacts)
    .map(({ e, label }) => ({ email: e.email, full_name: e.fullName ?? undefined, title: e.title ?? undefined, why: `${label}${e.title ? `: ${e.title}` : ""}` }))

  const out = await saveContacts(company, ctx, evidence, picks, (saved, results) => {
    const head = saved
      ? `Saved ${saved} buyer contact(s).`
      : picks.length
        ? "Candidates found, but none passed the checks."
        : "No procurement, technical or owner contact found."
    const rejected = results.filter((r) => !r.saved).map((r) => `${r.email} (${r.reason})`)
    return `${head} ${[...notes].join("; ")}; ${reveals} paid reveal(s).${rejected.length ? ` Rejected: ${rejected.join("; ")}.` : ""}`
  })
  return { saved: out.saved, summary: out.summary, inputTokens: 0, outputTokens: 0, stopReason: "rules" }
}
