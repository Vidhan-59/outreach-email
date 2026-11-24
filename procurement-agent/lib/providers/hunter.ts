import { fetchJson } from "@/lib/http"
import { env } from "@/lib/env"

/**
 * Hunter.io REST API v2: domain search, email finder, email verifier.
 * Docs: https://hunter.io/api-documentation/v2
 */
const BASE = "https://api.hunter.io/v2"

const str = (v: unknown) => (typeof v === "string" && v.trim() ? v.trim() : null)

function url(path: string, params: Record<string, string | number | undefined>) {
  const u = new URL(`${BASE}/${path}`)
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== "") u.searchParams.set(k, String(v))
  u.searchParams.set("api_key", env().HUNTER_API_KEY ?? "")
  return u.toString()
}

export const HUNTER_DEPARTMENTS = [
  "executive",
  "it",
  "finance",
  "management",
  "sales",
  "legal",
  "support",
  "hr",
  "marketing",
  "communication",
  "education",
  "design",
  "health",
  "operations",
] as const

export interface HunterPerson {
  email: string
  first_name: string | null
  last_name: string | null
  position: string | null
  seniority: string | null
  department: string | null
  confidence: number | null
  verification_status: string | null
  linkedin: string | null
  source_url: string | null
}

export async function hunterDomainSearch(
  domain: string,
  opts: { seniority?: string[]; department?: string[] },
): Promise<{ pattern: string | null; accept_all: boolean | null; people: HunterPerson[] }> {
  const { data } = await fetchJson<{ data?: Record<string, unknown> }>(
    "hunter",
    url("domain-search", {
      domain,
      type: "personal",
      limit: 10,
      seniority: opts.seniority?.join(","),
      department: opts.department?.join(","),
    }),
  )
  const d = data?.data ?? {}
  const emails = Array.isArray(d.emails) ? (d.emails as Record<string, unknown>[]) : []
  return {
    pattern: str(d.pattern),
    accept_all: typeof d.accept_all === "boolean" ? d.accept_all : null,
    people: emails
      .map((e) => {
        const sources = Array.isArray(e.sources) ? (e.sources as Record<string, unknown>[]) : []
        const verification = e.verification as Record<string, unknown> | undefined
        return {
          email: (str(e.value) ?? "").toLowerCase(),
          first_name: str(e.first_name),
          last_name: str(e.last_name),
          position: str(e.position),
          seniority: str(e.seniority),
          department: str(e.department),
          confidence: typeof e.confidence === "number" ? e.confidence : null,
          verification_status: str(verification?.status),
          linkedin: str(e.linkedin),
          source_url: str(sources[0]?.uri),
        }
      })
      .filter((p) => p.email),
  }
}

export interface HunterFound {
  found: boolean
  email: string | null
  score: number | null
  position: string | null
  verification_status: string | null
}

export async function hunterFindEmail(domain: string, firstName: string, lastName: string): Promise<HunterFound> {
  const { data } = await fetchJson<{ data?: Record<string, unknown> }>(
    "hunter",
    url("email-finder", { domain, first_name: firstName, last_name: lastName }),
  )
  const d = data?.data ?? {}
  const email = str(d.email)
  const verification = d.verification as Record<string, unknown> | undefined
  return {
    found: Boolean(email),
    email: email?.toLowerCase() ?? null,
    score: typeof d.score === "number" ? d.score : null,
    position: str(d.position),
    verification_status: str(verification?.status),
  }
}

export interface HunterVerification {
  status: string // valid | invalid | accept_all | webmail | disposable | unknown
  score: number | null
}

export async function hunterVerifyEmail(email: string): Promise<HunterVerification> {
  // The verifier answers 202 while it is still checking: poll a few times.
  for (let attempt = 0; attempt < 4; attempt++) {
    const { status, data } = await fetchJson<{ data?: Record<string, unknown> }>("hunter", url("email-verifier", { email }), {
      timeoutMs: 30_000,
    })
    if (status === 200 && data?.data) {
      const d = data.data
      return { status: str(d.status) ?? "unknown", score: typeof d.score === "number" ? d.score : null }
    }
    await new Promise((r) => setTimeout(r, 3000 * (attempt + 1)))
  }
  return { status: "unknown", score: null }
}
