import { scrypt as scryptCb, timingSafeEqual, randomBytes, createHash } from "node:crypto"
import { promisify } from "node:util"
import { cookies } from "next/headers"
import { SignJWT, jwtVerify } from "jose"
import { env } from "@/lib/env"

const scrypt = promisify(scryptCb) as (pw: string, salt: Buffer, len: number, opts: object) => Promise<Buffer>

export const SESSION_COOKIE = "pca_session"
const SESSION_DAYS = 7

export class AuthError extends Error {
  constructor(message = "Not signed in") {
    super(message)
  }
}

/* ------------------------------------------------------------- passwords */

/** Format: scrypt$N$r$p$saltB64$hashB64 (same as scripts/hash-password.mjs). */
export async function verifyPassword(password: string, stored: string): Promise<boolean> {
  const parts = stored.split("$")
  if (parts.length !== 6 || parts[0] !== "scrypt") return false
  const [, n, r, p, saltB64, hashB64] = parts as [string, string, string, string, string, string]
  const expected = Buffer.from(hashB64, "base64")
  const actual = await scrypt(password, Buffer.from(saltB64, "base64"), expected.length, {
    N: Number(n),
    r: Number(r),
    p: Number(p),
    maxmem: 64 * 1024 * 1024,
  })
  return actual.length === expected.length && timingSafeEqual(actual, expected)
}

function users(): Map<string, string> {
  const map = new Map<string, string>()
  for (const entry of env().AUTH_USERS.split(",")) {
    const i = entry.indexOf(":")
    if (i > 0) map.set(entry.slice(0, i).trim().toLowerCase(), entry.slice(i + 1).trim())
  }
  return map
}

// A real-looking hash so unknown emails take the same time as known ones.
const DUMMY_HASH = `scrypt$16384$8$1$${randomBytes(16).toString("base64")}$${randomBytes(32).toString("base64")}`

export async function checkCredentials(email: string, password: string): Promise<string | null> {
  const normalized = email.trim().toLowerCase()
  const stored = users().get(normalized)
  const ok = await verifyPassword(password, stored ?? DUMMY_HASH)
  return ok && stored ? normalized : null
}

/* -------------------------------------------------------------- sessions */

function key() {
  return new TextEncoder().encode(env().SESSION_SECRET)
}

export async function createSessionToken(email: string): Promise<string> {
  return new SignJWT({ sub: email })
    .setProtectedHeader({ alg: "HS256" })
    .setIssuedAt()
    .setExpirationTime(`${SESSION_DAYS}d`)
    .sign(key())
}

export const sessionCookieOptions = {
  httpOnly: true,
  secure: process.env.NODE_ENV === "production",
  sameSite: "lax" as const,
  path: "/",
  maxAge: SESSION_DAYS * 24 * 60 * 60,
}

export async function currentUser(): Promise<string | null> {
  const token = (await cookies()).get(SESSION_COOKIE)?.value
  if (!token) return null
  try {
    const { payload } = await jwtVerify(token, key(), { algorithms: ["HS256"] })
    const email = typeof payload.sub === "string" ? payload.sub : null
    // A user removed from AUTH_USERS loses access immediately.
    return email && users().has(email) ? email : null
  } catch {
    return null
  }
}

export async function requireUser(): Promise<string> {
  const user = await currentUser()
  if (!user) throw new AuthError()
  return user
}

/** Rejects cross-site form posts: the browser's Origin must match the host serving the request. */
export function assertSameOrigin(request: Request) {
  const origin = request.headers.get("origin")
  if (!origin) return // same-origin fetches from older browsers / server-to-server
  const host = request.headers.get("x-forwarded-host") ?? request.headers.get("host")
  if (!host || new URL(origin).host !== host) throw new AuthError("Cross-site request blocked")
}

/* ------------------------------------------------------------ sync token */

export function checkSyncToken(request: Request): boolean {
  const expected = env().SYNC_API_TOKEN
  if (!expected) return false
  const header = request.headers.get("authorization") ?? ""
  const given = header.startsWith("Bearer ") ? header.slice(7) : ""
  // Compare digests so lengths always match.
  const a = createHash("sha256").update(given).digest()
  const b = createHash("sha256").update(expected).digest()
  return timingSafeEqual(a, b)
}
