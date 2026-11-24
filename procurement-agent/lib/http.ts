/** JSON fetch with a timeout and retries on 429 / 5xx (honours Retry-After). */

export class ProviderError extends Error {
  constructor(
    readonly provider: string,
    readonly status: number,
    message: string,
    /** Worth retrying later (rate limit, outage) as opposed to a bad request or missing plan access. */
    readonly transient: boolean,
  ) {
    super(`${provider} ${status}: ${message}`)
  }
}

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms))

export async function fetchJson<T>(
  provider: string,
  url: string,
  init: RequestInit & { timeoutMs?: number; retries?: number } = {},
): Promise<{ status: number; data: T }> {
  const { timeoutMs = 25_000, retries = 3, ...rest } = init
  let lastError: unknown
  for (let attempt = 0; attempt <= retries; attempt++) {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), timeoutMs)
    try {
      const res = await fetch(url, { ...rest, signal: controller.signal })
      const text = await res.text()
      let data: unknown = null
      try {
        data = text ? JSON.parse(text) : null
      } catch {
        data = { raw: text.slice(0, 500) }
      }
      if (res.ok) return { status: res.status, data: data as T }
      const transient = res.status === 429 || res.status >= 500
      const message = extractMessage(data) ?? res.statusText
      if (!transient || attempt === retries) throw new ProviderError(provider, res.status, message, transient)
      const retryAfter = Number(res.headers.get("retry-after"))
      await sleep(Number.isFinite(retryAfter) && retryAfter > 0 ? Math.min(retryAfter * 1000, 30_000) : 1000 * 2 ** attempt)
    } catch (err) {
      if (err instanceof ProviderError) throw err
      lastError = err // network error or timeout
      if (attempt === retries) break
      await sleep(1000 * 2 ** attempt)
    } finally {
      clearTimeout(timer)
    }
  }
  throw new ProviderError(provider, 0, `network error: ${String((lastError as Error)?.message ?? lastError)}`, true)
}

function extractMessage(data: unknown): string | undefined {
  if (!data || typeof data !== "object") return undefined
  const d = data as Record<string, unknown>
  const candidates = [d.error, d.message, d.error_message, (d.errors as { details?: string }[] | undefined)?.[0]?.details]
  const found = candidates.find((c) => typeof c === "string")
  return typeof found === "string" ? found.slice(0, 300) : undefined
}
