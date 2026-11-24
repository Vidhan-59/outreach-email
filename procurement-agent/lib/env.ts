import * as z from "zod/v4"

/**
 * Server configuration, validated once per process. Providers are optional:
 * each data source is switched on only when its key is present.
 */
const schema = z.object({
  DATABASE_URL: z.string().min(1, "DATABASE_URL is not set"),
  ANTHROPIC_API_KEY: z.string().optional(),
  SESSION_SECRET: z.string().min(32, "SESSION_SECRET must be at least 32 characters"),
  AUTH_USERS: z.string().min(1, "AUTH_USERS is not set"),
  SYNC_API_TOKEN: z.string().min(32, "SYNC_API_TOKEN must be at least 32 characters").optional(),

  APOLLO_API_KEY: z.string().optional(),
  PROSPEO_API_KEY: z.string().optional(),
  HUNTER_API_KEY: z.string().optional(),
  FIRECRAWL_API_KEY: z.string().optional(),

  // rules = no language model (no Anthropic key needed); claude = Claude tool-use agent; auto = claude when a key is set.
  ENRICH_MODE: z.enum(["auto", "rules", "claude"]).default("auto"),
  CLAUDE_MODEL: z.string().default("claude-opus-5-5"),
  CLAUDE_EFFORT: z.enum(["low", "medium", "high", "xhigh", "max"]).default("medium"),
  MAX_CONTACTS_PER_COMPANY: z.coerce.number().int().min(1).max(10).default(3),
  MAX_REVEALS_PER_COMPANY: z.coerce.number().int().min(0).max(20).default(4),
  MAX_CREDITS_PER_JOB: z.coerce.number().min(0).default(600),
  COMPANY_CONCURRENCY: z.coerce.number().int().min(1).max(10).default(3),
  VERIFY_ALL_EMAILS: z
    .string()
    .optional()
    .transform((v) => v === "true" || v === "1"),
  FIRECRAWL_TOOLS: z.string().default("firecrawl_scrape,firecrawl_map,firecrawl_search"),
  EXTRA_MCP_SERVERS: z.string().optional(),
})

export type Env = z.infer<typeof schema>

let cached: Env | undefined

export function env(): Env {
  if (cached) return cached
  const blankToUndefined = Object.fromEntries(
    Object.entries(process.env).map(([k, v]) => [k, v === "" ? undefined : v]),
  )
  const parsed = schema.safeParse(blankToUndefined)
  if (!parsed.success) {
    const problems = parsed.error.issues.map((i) => `${i.path.join(".")}: ${i.message}`).join("; ")
    throw new Error(`Configuration error: ${problems}`)
  }
  cached = parsed.data
  return cached
}

export interface ExtraMcpServer {
  name: string
  url: string
  authorization_token?: string
}

export function extraMcpServers(): ExtraMcpServer[] {
  const raw = env().EXTRA_MCP_SERVERS
  if (!raw) return []
  const parsed = z
    .array(z.object({ name: z.string().regex(/^[a-z0-9_-]{1,40}$/i), url: z.url(), authorization_token: z.string().optional() }))
    .safeParse(JSON.parse(raw))
  if (!parsed.success) throw new Error("EXTRA_MCP_SERVERS must be a JSON array of {name, url, authorization_token?}")
  return parsed.data
}

/** Which enrichment engine runs: the Claude agent, or the rule-based pipeline (no LLM). */
export function enrichMode(): "claude" | "rules" {
  const e = env()
  if (e.ENRICH_MODE === "auto") return e.ANTHROPIC_API_KEY ? "claude" : "rules"
  return e.ENRICH_MODE
}

/** Which capabilities are switched on, for the UI and the agent prompt. */
export function capabilities() {
  const e = env()
  return {
    mode: enrichMode(),
    claude: Boolean(e.ANTHROPIC_API_KEY),
    apollo: Boolean(e.APOLLO_API_KEY),
    prospeo: Boolean(e.PROSPEO_API_KEY),
    hunter: Boolean(e.HUNTER_API_KEY),
    firecrawl: Boolean(e.FIRECRAWL_API_KEY),
    extraMcp: extraMcpServers().map((s) => s.name),
    model: e.CLAUDE_MODEL,
    effort: e.CLAUDE_EFFORT,
    sync: Boolean(e.SYNC_API_TOKEN),
  }
}
