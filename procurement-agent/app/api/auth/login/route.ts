import { NextResponse } from "next/server"
import { checkCredentials, createSessionToken, SESSION_COOKIE, sessionCookieOptions, assertSameOrigin, AuthError } from "@/lib/auth"
import { audit } from "@/lib/db"

// Per-instance throttle (serverless instances don't share memory; scrypt + delay slow brute force further).
const attempts = new Map<string, { count: number; until: number }>()

export async function POST(request: Request) {
  try {
    assertSameOrigin(request)
  } catch (err) {
    if (err instanceof AuthError) return NextResponse.json({ error: err.message }, { status: 403 })
    throw err
  }
  const ip = request.headers.get("x-forwarded-for")?.split(",")[0]?.trim() ?? "unknown"
  const now = Date.now()
  const entry = attempts.get(ip)
  if (entry && entry.count >= 8 && entry.until > now) {
    return NextResponse.json({ error: "Too many attempts. Try again in 15 minutes." }, { status: 429 })
  }

  const body = (await request.json().catch(() => ({}))) as { email?: string; password?: string }
  const email = await checkCredentials(String(body.email ?? ""), String(body.password ?? ""))
  if (!email) {
    attempts.set(ip, { count: (entry?.until ?? 0) > now ? (entry?.count ?? 0) + 1 : 1, until: now + 15 * 60_000 })
    await new Promise((r) => setTimeout(r, 400))
    return NextResponse.json({ error: "Wrong email or password" }, { status: 401 })
  }
  attempts.delete(ip)
  await audit(email, "login", { ip }).catch(() => {})
  const res = NextResponse.json({ ok: true })
  res.cookies.set(SESSION_COOKIE, await createSessionToken(email), sessionCookieOptions)
  return res
}
