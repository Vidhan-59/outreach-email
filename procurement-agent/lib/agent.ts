import Anthropic from "@anthropic-ai/sdk"
import { betaZodTool } from "@anthropic-ai/sdk/helpers/beta/zod"
import * as z from "zod/v4"
import { env, extraMcpServers } from "@/lib/env"
import { saveContacts, type AgentResult, type CompanyRow, type Evidence } from "@/lib/contacts-store"
import { BUSINESS_CONTEXT } from "@/lib/business"
import { cachedCall, type SpendContext } from "@/lib/credits"
import { roleTier, TARGET_SENIORITIES } from "@/lib/roles"
import { belongsToDomain, urlHost } from "@/lib/compliance"
import { apolloRevealEmail, apolloSearchPeople, type ApolloCandidate } from "@/lib/providers/apollo"
import { prospeoRevealEmail, prospeoSearchPeople, type ProspeoCandidate } from "@/lib/providers/prospeo"
import { HUNTER_DEPARTMENTS, hunterDomainSearch, hunterFindEmail } from "@/lib/providers/hunter"
import { ProviderError } from "@/lib/http"

export type { AgentResult, CompanyRow } from "@/lib/contacts-store"

const EMAIL_RE = /[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}/g
const TIME_BUDGET_MS = 200_000 // leaves headroom inside a 300 s function

const SYSTEM_PROMPT = `You are a B2B research agent that finds the right buyer contacts at one target company.

${BUSINESS_CONTEXT}

How to work:
1. Start with the free people search (Apollo search costs nothing). Ask for buying, technical and owner titles.
   If it finds no one useful, try Prospeo search, then Hunter domain search, then the company website tools
   (look for team, about, leadership or contact pages) if they are available.
2. Choose the best candidates by tier (1 before 2 before 3), seniority and how clearly the title matches.
   Reveal emails only for people you would actually contact: every reveal costs money and the number of
   reveals per company is capped.
3. When you found a person's name on the website but no email, use hunter_find_email with their name.
4. Finish by calling save_contacts exactly once with the people worth contacting (best first, at most the
   limit given), each with a one-line reason. Call it with an empty list if nobody suitable was found.
   Then reply with a one-sentence summary and stop.

Rules:
- Never invent, guess or construct an email address. Only use addresses a tool returned; save_contacts
  rejects anything else.
- Only work-domain addresses of the target company. No personal webmail, no generic info@/sales@ inboxes
  unless the company is tiny and nothing else exists.
- Do not collect phone numbers or personal social profiles.
- Be economical: few tool calls, no repeated searches with the same filters.`

function companyBrief(c: CompanyRow, maxContacts: number, maxReveals: number, tools: string[]) {
  return `Target company:
- Name: ${c.name}
- Domain: ${c.domain}${c.website ? `\n- Website: ${c.website}` : ""}
- Country: ${c.country ?? "unknown"}
- Industry: ${c.industry ?? "unknown"}${c.employees ? `\n- Employees: ${c.employees}` : ""}${c.segment ? `\n- Why they are a target: ${c.segment}` : ""}${
    c.description ? `\n- Description: ${c.description.slice(0, 600)}` : ""
  }

Limits for this company: save at most ${maxContacts} contacts; at most ${maxReveals} paid email reveals.
Tools available: ${tools.join(", ")}.`
}

function usesServerFallbacks(model: string) {
  return /^claude-(opus-5|opus-5-5|sonnet-5-5|fable-5)/.test(model)
}

export async function runCompanyAgent(company: CompanyRow, ctx: SpendContext): Promise<AgentResult> {
  const cfg = env()
  if (!cfg.ANTHROPIC_API_KEY) throw new Error("ANTHROPIC_API_KEY is not set")
  const started = Date.now()
  const maxContacts = cfg.MAX_CONTACTS_PER_COMPANY
  const maxReveals = cfg.MAX_REVEALS_PER_COMPANY
  const domain = company.domain.toLowerCase()

  const evidence = new Map<string, Evidence>()
  const apolloPeople = new Map<string, ApolloCandidate>()
  const prospeoPeople = new Map<string, ProspeoCandidate>()
  let reveals = 0
  let savedCount = 0
  let saveCalled = false

  const overTime = () => Date.now() - started > TIME_BUDGET_MS
  const timeNote = "Time budget for this company is used up: call save_contacts now with what you have."

  const record = (e: Evidence) => {
    const key = e.email.toLowerCase()
    const prev = evidence.get(key)
    // Keep the richest record; provider data beats a bare website mention.
    if (!prev || (prev.source === "website" && e.source !== "website")) evidence.set(key, { ...e, email: key })
  }

  const canReveal = () => {
    if (overTime()) return timeNote
    if (reveals >= maxReveals) return `Reveal limit reached (${maxReveals}) for this company. Save what you have.`
    return null
  }

  // The tool runner turns anything a tool throws into an error message for the model, so a throw
  // never reaches the workflow. Instead, remember the error, tell the model to stop, end the loop
  // and rethrow it below: a rate limit or outage then retries the whole company step later.
  let abortError: unknown = null
  const stopNote = "A data source is temporarily unavailable. Stop now and call no more tools: this company will be retried later."
  const abortWith = (err: unknown) => {
    abortError ??= err
    return stopNote
  }

  const providerFailure = (err: unknown) => {
    if (err instanceof ProviderError) {
      if (err.status === 401 || err.status === 403)
        return `${err.provider} rejected the request (${err.status}): the API key or plan does not allow this endpoint. Use another source.`
      if (err.transient) return abortWith(err) // rate limit / outage: let the workflow step retry later
      return `${err.provider} error ${err.status}: ${err.message}`
    }
    if (err instanceof Error && err.name === "BudgetExceededError") return err.message
    return abortWith(err)
  }

  const json = (v: unknown) => JSON.stringify(v)
  const tools: Parameters<Anthropic["beta"]["messages"]["toolRunner"]>[0]["tools"] = []
  const toolNames: string[] = []

  /* --------------------------------------------------------------- Apollo */
  if (cfg.APOLLO_API_KEY) {
    tools.push(
      betaZodTool({
        name: "apollo_search_people",
        description: `Search Apollo's database for people working at ${domain}. Free (no credits). Returns ids, names (last name may be partly hidden), titles and seniority, but no emails.`,
        inputSchema: z.object({
          titles: z.array(z.string().max(60)).max(15).optional().describe("Job titles to match, e.g. 'purchasing manager'"),
          seniorities: z.array(z.enum(TARGET_SENIORITIES as [string, ...string[]])).max(9).optional(),
          page: z.number().int().min(1).max(4).optional(),
        }),
        run: async (input) => {
          if (overTime()) return timeNote
          try {
            const params = { domain, titles: input.titles ?? [], seniorities: input.seniorities ?? [], page: input.page ?? 1 }
            const { result } = await cachedCall("apollo.search", params, ctx, () => apolloSearchPeople(domain, params), () => false)
            for (const p of result.people) apolloPeople.set(p.id, p)
            return json({
              total: result.total,
              people: result.people.map((p) => ({
                person_id: p.id,
                name: [p.first_name, p.last_name].filter(Boolean).join(" "),
                title: p.title,
                seniority: p.seniority,
                tier: roleTier(p.title, company.employees).tier,
                has_email: p.has_email,
              })),
            })
          } catch (err) {
            return providerFailure(err)
          }
        },
      }),
      betaZodTool({
        name: "apollo_reveal_email",
        description: "Reveal the work email of a person returned by apollo_search_people. Costs 1 credit when an email is found. Counts toward the reveal limit.",
        inputSchema: z.object({
          person_id: z.string().max(64),
          reason: z.string().max(200).describe("Why this person is worth contacting"),
        }),
        run: async (input) => {
          const blocked = canReveal()
          if (blocked) return blocked
          const candidate = apolloPeople.get(input.person_id)
          if (!candidate) return "Unknown person_id: only people returned by apollo_search_people for this company can be revealed."
          reveals++
          try {
            const { result } = await cachedCall("apollo.reveal", { id: input.person_id }, ctx, () => apolloRevealEmail(input.person_id), (r) => r.found)
            if (!result.email) return json({ found: false })
            if (!belongsToDomain(result.email, domain) && result.organization_domain && !belongsToDomain(`x@${result.organization_domain}`, domain))
              return json({ found: false, note: "Apollo returned an address at a different company; ignored." })
            record({
              email: result.email,
              source: "apollo",
              sourceUrl: null,
              personId: input.person_id,
              providerStatus: result.email_status,
              firstName: result.first_name,
              lastName: result.last_name,
              fullName: result.name,
              title: result.title ?? candidate.title,
              seniority: result.seniority ?? candidate.seniority,
              department: result.departments[0] ?? null,
              linkedin: result.linkedin_url,
            })
            return json({ found: true, email: result.email, email_status: result.email_status, name: result.name, title: result.title })
          } catch (err) {
            return providerFailure(err)
          }
        },
      }),
    )
    toolNames.push("apollo_search_people", "apollo_reveal_email")
  }

  /* -------------------------------------------------------------- Prospeo */
  if (cfg.PROSPEO_API_KEY) {
    tools.push(
      betaZodTool({
        name: "prospeo_search_people",
        description: `Search Prospeo for people at ${domain}. Costs 1 credit per page. Use when Apollo has no suitable person. No emails returned.`,
        inputSchema: z.object({
          titles: z.array(z.string().max(60)).max(15).optional(),
          page: z.number().int().min(1).max(3).optional(),
        }),
        run: async (input) => {
          if (overTime()) return timeNote
          try {
            const params = { domain, titles: input.titles ?? [], page: input.page ?? 1 }
            const { result } = await cachedCall("prospeo.search", params, ctx, () => prospeoSearchPeople(domain, params), (r) => r.people.length > 0)
            for (const p of result.people) prospeoPeople.set(p.id, p)
            return json({
              people: result.people.map((p) => ({ person_id: p.id, name: p.full_name, title: p.title, tier: roleTier(p.title, company.employees).tier })),
            })
          } catch (err) {
            return providerFailure(err)
          }
        },
      }),
      betaZodTool({
        name: "prospeo_reveal_email",
        description: "Reveal the verified work email of a person from prospeo_search_people. Costs 1 credit when found. Counts toward the reveal limit.",
        inputSchema: z.object({ person_id: z.string().max(64), reason: z.string().max(200) }),
        run: async (input) => {
          const blocked = canReveal()
          if (blocked) return blocked
          const candidate = prospeoPeople.get(input.person_id)
          if (!candidate) return "Unknown person_id: only people returned by prospeo_search_people for this company can be revealed."
          reveals++
          try {
            const { result } = await cachedCall("prospeo.reveal", { id: input.person_id }, ctx, () => prospeoRevealEmail(input.person_id), (r) => r.found)
            if (!result.email || !belongsToDomain(result.email, domain)) return json({ found: false })
            record({
              email: result.email,
              source: "prospeo",
              sourceUrl: null,
              personId: input.person_id,
              providerStatus: result.email_status,
              firstName: result.first_name,
              lastName: result.last_name,
              fullName: result.full_name ?? candidate.full_name,
              title: result.title ?? candidate.title,
              seniority: candidate.seniority,
              department: null,
              linkedin: result.linkedin_url,
            })
            return json({ found: true, email: result.email, email_status: result.email_status, title: result.title ?? candidate.title })
          } catch (err) {
            return providerFailure(err)
          }
        },
      }),
    )
    toolNames.push("prospeo_search_people", "prospeo_reveal_email")
  }

  /* --------------------------------------------------------------- Hunter */
  if (cfg.HUNTER_API_KEY) {
    tools.push(
      betaZodTool({
        name: "hunter_domain_search",
        description: `List publicly sourced work emails at ${domain} with positions (Hunter). Costs about 1 credit per call. Also returns the company's email pattern.`,
        inputSchema: z.object({
          seniority: z.array(z.enum(["junior", "senior", "executive"])).max(3).optional(),
          department: z.array(z.enum(HUNTER_DEPARTMENTS)).max(5).optional(),
        }),
        run: async (input) => {
          if (overTime()) return timeNote
          try {
            const params = { domain, seniority: input.seniority ?? [], department: input.department ?? [] }
            const { result } = await cachedCall("hunter.domain_search", params, ctx, () => hunterDomainSearch(domain, params), (r) => r.people.length > 0)
            for (const p of result.people) {
              if (!belongsToDomain(p.email, domain)) continue
              record({
                email: p.email,
                source: "hunter",
                sourceUrl: p.source_url,
                personId: null,
                providerStatus: p.verification_status,
                firstName: p.first_name,
                lastName: p.last_name,
                fullName: [p.first_name, p.last_name].filter(Boolean).join(" ") || null,
                title: p.position,
                seniority: p.seniority,
                department: p.department,
                linkedin: p.linkedin,
              })
            }
            return json({
              pattern: result.pattern,
              accept_all: result.accept_all,
              people: result.people.map((p) => ({
                email: p.email,
                name: [p.first_name, p.last_name].filter(Boolean).join(" "),
                position: p.position,
                tier: roleTier(p.position, company.employees).tier,
                confidence: p.confidence,
              })),
            })
          } catch (err) {
            return providerFailure(err)
          }
        },
      }),
      betaZodTool({
        name: "hunter_find_email",
        description: `Find the work email at ${domain} for a named person (e.g. found on the company website). Costs 1 credit when found. Counts toward the reveal limit.`,
        inputSchema: z.object({
          first_name: z.string().min(1).max(60),
          last_name: z.string().min(1).max(60),
          title: z.string().max(100).optional().describe("Their job title, if known"),
          reason: z.string().max(200),
        }),
        run: async (input) => {
          const blocked = canReveal()
          if (blocked) return blocked
          reveals++
          try {
            const key = { domain, first: input.first_name.toLowerCase(), last: input.last_name.toLowerCase() }
            const { result } = await cachedCall("hunter.find", key, ctx, () => hunterFindEmail(domain, input.first_name, input.last_name), (r) => r.found)
            if (!result.email || !belongsToDomain(result.email, domain)) return json({ found: false })
            record({
              email: result.email,
              source: "hunter",
              sourceUrl: null,
              personId: null,
              providerStatus: result.verification_status,
              firstName: input.first_name,
              lastName: input.last_name,
              fullName: `${input.first_name} ${input.last_name}`,
              title: result.position ?? input.title ?? null,
              seniority: null,
              department: null,
              linkedin: null,
            })
            return json({ found: true, email: result.email, score: result.score })
          } catch (err) {
            return providerFailure(err)
          }
        },
      }),
    )
    toolNames.push("hunter_domain_search", "hunter_find_email")
  }

  /* ------------------------------------------------------- save_contacts */
  tools.push(
    betaZodTool({
      name: "save_contacts",
      description: `Save the final contacts for this company (best first, at most ${maxContacts}). Call once, at the end. Emails must come from earlier tool results.`,
      inputSchema: z.object({
        contacts: z
          .array(
            z.object({
              email: z.string().max(120),
              full_name: z.string().max(120).optional(),
              title: z.string().max(120).optional(),
              why: z.string().max(240).describe("One line: why this person is the right contact"),
            }),
          )
          .max(10),
        summary: z.string().max(400).describe("One or two sentences on what was found for this company"),
      }),
      run: async (input) => {
        if (abortError) return stopNote
        saveCalled = true
        try {
          const out = await saveContacts(company, ctx, evidence, input.contacts, input.summary)
          savedCount += out.saved
          return json({ saved: out.saved, results: out.results })
        } catch (err) {
          return providerFailure(err)
        }
      },
    }),
  )
  toolNames.push("save_contacts")

  /* ------------------------------------------- remote MCP servers (Claude MCP connector) */
  const mcpServers: { type: "url"; url: string; name: string; authorization_token?: string }[] = []
  const mcpToolsets: { type: "mcp_toolset"; mcp_server_name: string; default_config?: { enabled: boolean }; configs?: Record<string, { enabled: boolean }> }[] = []
  if (cfg.FIRECRAWL_API_KEY) {
    mcpServers.push({ type: "url", url: "https://mcp.firecrawl.dev/v2/mcp", name: "firecrawl", authorization_token: cfg.FIRECRAWL_API_KEY })
    const allowed = cfg.FIRECRAWL_TOOLS.split(",").map((t) => t.trim()).filter(Boolean)
    mcpToolsets.push({
      type: "mcp_toolset",
      mcp_server_name: "firecrawl",
      default_config: { enabled: false },
      configs: Object.fromEntries(allowed.map((t) => [t, { enabled: true }])),
    })
    toolNames.push(`company website tools (Firecrawl: ${allowed.join(", ")}; only use them on ${domain})`)
  }
  for (const s of extraMcpServers()) {
    mcpServers.push({ type: "url", url: s.url, name: s.name, ...(s.authorization_token ? { authorization_token: s.authorization_token } : {}) })
    mcpToolsets.push({ type: "mcp_toolset", mcp_server_name: s.name })
    toolNames.push(`${s.name} (MCP)`)
  }

  /* ------------------------------------------------------------- the loop */
  const client = new Anthropic({ apiKey: cfg.ANTHROPIC_API_KEY, timeout: 120_000, maxRetries: 2 })
  const betas: string[] = []
  if (mcpServers.length) betas.push("mcp-client-2025-11-20")
  const fallbacks = usesServerFallbacks(cfg.CLAUDE_MODEL)
  if (fallbacks) betas.push("server-side-fallback-2026-07-01")

  const runner = client.beta.messages.toolRunner({
    model: cfg.CLAUDE_MODEL,
    max_tokens: 16000,
    max_iterations: 18,
    thread: false,
    cache_control: { type: "ephemeral" },
    output_config: { effort: cfg.CLAUDE_EFFORT },
    system: SYSTEM_PROMPT,
    messages: [{ role: "user", content: companyBrief(company, maxContacts, maxReveals, toolNames) }],
    tools: [...tools, ...mcpToolsets],
    ...(mcpServers.length ? { mcp_servers: mcpServers } : {}),
    ...(betas.length ? { betas } : {}),
    ...(fallbacks ? { fallbacks: "default" as const } : {}),
  })

  let inputTokens = 0
  let outputTokens = 0
  let last: Anthropic.Beta.BetaMessage | undefined
  for await (const message of runner) {
    last = message
    inputTokens += (message.usage.input_tokens ?? 0) + (message.usage.cache_read_input_tokens ?? 0) + (message.usage.cache_creation_input_tokens ?? 0)
    outputTokens += message.usage.output_tokens ?? 0
    collectWebsiteEmails(message, domain, record)
    if (abortError) break
  }
  if (abortError) throw abortError

  const finalText =
    last?.content
      .filter((b): b is Anthropic.Beta.BetaTextBlock => b.type === "text")
      .map((b) => b.text)
      .join(" ")
      .trim() ?? ""
  let summary = finalText.slice(0, 500)
  if (last?.stop_reason === "refusal") summary = `Model declined this company (${last.stop_details?.category ?? "no category"}).`
  if (!saveCalled && !summary) summary = "The agent ended without saving contacts."

  return { saved: savedCount, summary, inputTokens, outputTokens, stopReason: last?.stop_reason ?? null }
}

/**
 * Plain text of an MCP tool result. Reads the raw text instead of JSON.stringify-ing it, because
 * escaping turns a line break into a literal "\n", and "\njane@acme.com" then matched as "njane@acme.com".
 */
function resultText(content: unknown): string {
  if (typeof content === "string") return content
  if (Array.isArray(content)) return content.map(resultText).join("\n")
  if (content && typeof content === "object") {
    const o = content as Record<string, unknown>
    if (typeof o.text === "string") return o.text
    return Object.values(o).map(resultText).join("\n")
  }
  return ""
}

/**
 * Emails that appear in website pages read through MCP tools (e.g. a team
 * page listing "jane.doe@company.com") become saveable evidence, but only on
 * the company's own domain.
 */
function collectWebsiteEmails(message: Anthropic.Beta.BetaMessage, domain: string, record: (e: Evidence) => void) {
  const urls = new Map<string, string | null>()
  for (const block of message.content as unknown as Record<string, unknown>[]) {
    if (block.type === "mcp_tool_use") {
      const input = block.input as Record<string, unknown> | undefined
      urls.set(String(block.id), typeof input?.url === "string" ? input.url : null)
    }
  }
  for (const block of message.content as unknown as Record<string, unknown>[]) {
    if (block.type !== "mcp_tool_result") continue
    // Only pages fetched from the company's own site count as "website" evidence. Search results,
    // other sites and data-broker pages (which often list pattern-guessed addresses) do not.
    const sourceUrl = urls.get(String(block.tool_use_id)) ?? null
    if (!sourceUrl || !belongsToDomain(urlHost(sourceUrl), domain)) continue
    for (const match of resultText(block.content).matchAll(EMAIL_RE)) {
      const email = match[0].toLowerCase()
      if (!belongsToDomain(email, domain) || /\.(png|jpe?g|gif|webp|svg)$/.test(email)) continue
      record({
        email,
        source: "website",
        sourceUrl,
        personId: null,
        providerStatus: null,
        firstName: null,
        lastName: null,
        fullName: null,
        title: null,
        seniority: null,
        department: null,
        linkedin: null,
      })
    }
  }
}
