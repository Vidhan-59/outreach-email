/**
 * Ranks job titles for a raw-material supplier's outreach:
 *  1 = buys raw materials (procurement, purchasing, sourcing, supply chain)
 *  2 = specifies raw materials (R&D, formulation, product development, quality, regulatory)
 *  3 = decides at a small company (owner, founder, MD, CEO, GM, operations head)
 *  9 = other
 */
const TIER1 = /\b(procure\w*|purchas\w*|sourcing|buyer|buying|supply chain|category manager|vendor|import\w*|commodit\w*|materials? manager)\b/i
const TIER2 = /\b(r\s*&\s*d|research|formulat\w*|product develop\w*|npd|innovation|quality|qa|qc|regulatory|technical|scientist|chemist|nutrition\w*|lab(oratory)?)\b/i
const TIER3 = /\b(owner|founder|co-?founder|ceo|chief executive|managing director|md|president|general manager|gm|coo|chief operating|head of operations|operations (director|manager)|director|partner|proprietor)\b/i
const EXCLUDE = /\b(intern|internship|student|trainee|apprentice)\b/i
/**
 * Functions that neither buy nor specify raw materials. Checked after Tier 1, so "Sales & Purchasing
 * Manager" still counts as a buyer, but "Sales Director", "Technical Sales" or "Market Research Lead"
 * no longer pass as Tier 2 or Tier 3.
 */
const NON_BUYER =
  /\b(sales|marketing|market research|brand|business development|bd|account (manager|executive|director)|key accounts?|customer (service|success|support|care)|human resources|hr|people|talent|recruit\w*|finance|financial|cfo|accounting|accountant|controller|treasur\w*|it|information technology|software|legal|counsel|communications|public relations|pr|media|e-?commerce|digital|investor relations)\b/i

export function roleTier(title: string | null | undefined, employees?: number | null): { tier: 1 | 2 | 3 | 9; label: string } {
  const t = (title ?? "").trim()
  if (!t || EXCLUDE.test(t)) return { tier: 9, label: "Other" }
  if (TIER1.test(t)) return { tier: 1, label: "Procurement / purchasing" }
  if (NON_BUYER.test(t)) return { tier: 9, label: "Other (not a buying or technical role)" }
  if (TIER2.test(t)) return { tier: 2, label: "Technical / product" }
  if (TIER3.test(t)) {
    // Executives matter most where there is no purchasing team.
    if (employees == null || employees <= 200) return { tier: 3, label: "Owner / executive" }
    return { tier: 9, label: "Executive (large company)" }
  }
  return { tier: 9, label: "Other" }
}

/** Titles to ask the people databases for, best first. */
export const TARGET_TITLES = [
  "procurement manager",
  "purchasing manager",
  "head of procurement",
  "sourcing manager",
  "buyer",
  "supply chain manager",
  "raw material buyer",
  "r&d manager",
  "product development manager",
  "formulation scientist",
  "quality manager",
  "founder",
  "owner",
  "managing director",
  "ceo",
]

export const TARGET_SENIORITIES = ["owner", "founder", "c_suite", "partner", "vp", "head", "director", "manager", "senior"]
