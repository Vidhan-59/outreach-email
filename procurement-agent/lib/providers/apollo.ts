import { fetchJson } from "@/lib/http"
import { env } from "@/lib/env"

/**
 * Apollo.io REST API.
 *  - People API Search: free (0 credits), no emails, names partly hidden.
 *  - People Enrichment (match): 1 credit when an email is returned.
 * Docs: https://docs.apollo.io/reference/people-api-search, /people-enrichment
 */
const BASE = "https://api.apollo.io/api/v1"

function headers() {
  return {
    "Content-Type": "application/json",
    "Cache-Control": "no-cache",
    "x-api-key": env().APOLLO_API_KEY ?? "",
  }
}

export interface ApolloCandidate {
  id: string
  first_name: string | null
  last_name: string | null
  title: string | null
  seniority: string | null
  departments: string[]
  has_email: boolean | null
}

type ApolloPersonRaw = Record<string, unknown>

const str = (v: unknown) => (typeof v === "string" && v.trim() ? v.trim() : null)

export async function apolloSearchPeople(
  domain: string,
  opts: { titles?: string[]; seniorities?: string[]; page?: number },
): Promise<{ total: number | null; people: ApolloCandidate[] }> {
  const body = {
    q_organization_domains_list: [domain],
    ...(opts.titles?.length ? { person_titles: opts.titles, include_similar_titles: true } : {}),
    ...(opts.seniorities?.length ? { person_seniorities: opts.seniorities } : {}),
    page: opts.page ?? 1,
    per_page: 25,
  }
  const { data } = await fetchJson<{ people?: ApolloPersonRaw[]; total_entries?: number; pagination?: { total_entries?: number } }>(
    "apollo",
    `${BASE}/mixed_people/api_search`,
    { method: "POST", headers: headers(), body: JSON.stringify(body) },
  )
  const people = (data?.people ?? []).map((p) => ({
    id: String(p.id ?? ""),
    first_name: str(p.first_name),
    last_name: str(p.last_name) ?? str(p.last_name_obfuscated),
    title: str(p.title),
    seniority: str(p.seniority),
    departments: Array.isArray(p.departments) ? (p.departments as unknown[]).map(String) : [],
    has_email: typeof p.has_email === "boolean" ? p.has_email : null,
  }))
  return { total: data?.total_entries ?? data?.pagination?.total_entries ?? null, people: people.filter((p) => p.id) }
}

export interface ApolloRevealed {
  found: boolean
  email: string | null
  email_status: string | null
  first_name: string | null
  last_name: string | null
  name: string | null
  title: string | null
  seniority: string | null
  departments: string[]
  linkedin_url: string | null
  organization_domain: string | null
}

export async function apolloRevealEmail(personId: string): Promise<ApolloRevealed> {
  const { data } = await fetchJson<{ person?: Record<string, unknown> | null }>("apollo", `${BASE}/people/match`, {
    method: "POST",
    headers: headers(),
    // Work emails only: no personal emails, no phone numbers (they cost extra credits and aren't needed).
    body: JSON.stringify({ id: personId, reveal_personal_emails: false, reveal_phone_number: false }),
  })
  const p = data?.person ?? null
  const org = (p?.organization as Record<string, unknown> | undefined) ?? undefined
  const email = str(p?.email)
  return {
    found: Boolean(email),
    email: email?.toLowerCase() ?? null,
    email_status: str(p?.email_status),
    first_name: str(p?.first_name),
    last_name: str(p?.last_name),
    name: str(p?.name),
    title: str(p?.title),
    seniority: str(p?.seniority),
    departments: Array.isArray(p?.departments) ? (p?.departments as unknown[]).map(String) : [],
    linkedin_url: str(p?.linkedin_url),
    organization_domain: str(org?.primary_domain),
  }
}
