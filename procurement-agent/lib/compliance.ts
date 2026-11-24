import { createHash } from "node:crypto"
import { sql } from "@/lib/db"

/** General guidance per recipient country, not legal advice. */
export function countryRule(country: string | null | undefined): { emailAllowed: boolean; note: string } {
  const c = (country ?? "").trim().toLowerCase()
  if (c === "germany") return { emailAllowed: false, note: "Germany (UWG §7): cold B2B email needs prior consent. Use phone or trade fairs." }
  if (c === "canada") return { emailAllowed: false, note: "Canada (CASL): needs consent. Conspicuous-publication exception only with recorded evidence." }
  if (c === "united kingdom") return { emailAllowed: true, note: "UK PECR: corporate subscribers only (not sole traders/partnerships); clear opt-out." }
  if (c === "south africa") return { emailAllowed: true, note: "POPIA s69: one email asking for consent only." }
  if (EU.has(c)) return { emailAllowed: true, note: "GDPR legitimate interest: relevant B2B offer, state the data source (Art. 14), one-click opt-out." }
  if (c === "united states") return { emailAllowed: true, note: "CAN-SPAM: postal address, honest subject, working unsubscribe." }
  return { emailAllowed: true, note: "B2B email: identify the sender, relevant offer, working unsubscribe." }
}

const EU = new Set(
  ["austria", "belgium", "bulgaria", "croatia", "cyprus", "czech republic", "czechia", "denmark", "estonia", "finland", "france",
    "greece", "hungary", "ireland", "italy", "latvia", "lithuania", "luxembourg", "malta", "netherlands", "poland", "portugal",
    "romania", "slovakia", "slovenia", "spain", "sweden"],
)

const FREE_MAIL = /@(gmail|yahoo|hotmail|outlook|live|icloud|aol|gmx|proton|protonmail|yandex|mail|zoho)\./i

export function isFreeMail(email: string) {
  return FREE_MAIL.test(email)
}

export function hashValue(value: string) {
  return createHash("sha256").update(value.trim().toLowerCase()).digest("hex")
}

export function emailDomain(email: string) {
  return email.split("@")[1]?.toLowerCase() ?? ""
}

/** True when the email address or its domain is on the do-not-contact list. */
export async function isSuppressed(email: string): Promise<boolean> {
  const rows = (await sql()`
    SELECT 1 FROM suppression WHERE value_hash IN (${hashValue(email)}, ${hashValue(emailDomain(email))}) LIMIT 1
  `) as unknown[]
  return rows.length > 0
}

export async function isDomainSuppressed(domain: string): Promise<boolean> {
  const rows = (await sql()`SELECT 1 FROM suppression WHERE value_hash = ${hashValue(domain)} LIMIT 1`) as unknown[]
  return rows.length > 0
}

export async function suppress(value: string, kind: "email" | "domain", reason: string) {
  await sql()`
    INSERT INTO suppression (value_hash, kind, reason) VALUES (${hashValue(value)}, ${kind}, ${reason})
    ON CONFLICT (value_hash) DO NOTHING
  `
}

/** Does the email belong to the company's domain (or a subdomain of it)? */
export function belongsToDomain(email: string, domain: string) {
  const d = emailDomain(email)
  const base = domain.toLowerCase().replace(/^www\./, "")
  return d === base || d.endsWith(`.${base}`) || base.endsWith(`.${d}`)
}
