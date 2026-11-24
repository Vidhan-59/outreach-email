import { fetchJson } from "@/lib/http"
import { env } from "@/lib/env"

/**
 * Prospeo REST API (fallback when Apollo has no one at a company).
 *  - search-person: 1 credit per page of 25, no emails.
 *  - enrich-person: 1 credit when a verified email is returned.
 * Docs: https://prospeo.io/api-docs/search-person, /enrich-person
 */
const BASE = "https://api.prospeo.io"

function headers() {
  return { "Content-Type": "application/json", "X-KEY": env().PROSPEO_API_KEY ?? "" }
}

const str = (v: unknown) => (typeof v === "string" && v.trim() ? v.trim() : null)

export interface ProspeoCandidate {
  id: string
  full_name: string | null
  title: string | null
  seniority: string | null
}

export async function prospeoSearchPeople(
  domain: string,
  opts: { titles?: string[]; page?: number },
): Promise<{ people: ProspeoCandidate[] }> {
  const filters: Record<string, unknown> = { company: { websites: { include: [domain] } } }
  if (opts.titles?.length) filters.person_job_title = { include: opts.titles }
  const { data } = await fetchJson<{ results?: Record<string, unknown>[] }>("prospeo", `${BASE}/search-person`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ page: opts.page ?? 1, filters }),
  })
  const people = (data?.results ?? []).map((r) => {
    const person = (r.person as Record<string, unknown> | undefined) ?? r
    return {
      id: String(person.person_id ?? person.id ?? ""),
      full_name: str(person.full_name) ?? ([str(person.first_name), str(person.last_name)].filter(Boolean).join(" ") || null),
      title: str(person.job_title) ?? str(person.title),
      seniority: str(person.seniority),
    }
  })
  return { people: people.filter((p) => p.id) }
}

export interface ProspeoRevealed {
  found: boolean
  email: string | null
  email_status: string | null
  full_name: string | null
  first_name: string | null
  last_name: string | null
  title: string | null
  linkedin_url: string | null
}

export async function prospeoRevealEmail(personId: string): Promise<ProspeoRevealed> {
  const { data } = await fetchJson<{ person?: Record<string, unknown> }>("prospeo", `${BASE}/enrich-person`, {
    method: "POST",
    headers: headers(),
    body: JSON.stringify({ data: { person_id: personId }, only_verified_email: true }),
  })
  const p = data?.person ?? {}
  const emailObj = p.email as Record<string, unknown> | string | undefined
  const email = typeof emailObj === "string" ? emailObj : str(emailObj?.email)
  const status = typeof emailObj === "object" ? str(emailObj?.status) : null
  return {
    found: Boolean(email),
    email: email?.toLowerCase() ?? null,
    email_status: status,
    full_name: str(p.full_name),
    first_name: str(p.first_name),
    last_name: str(p.last_name),
    title: str(p.job_title) ?? str(p.title),
    linkedin_url: str(p.linkedin_url),
  }
}
