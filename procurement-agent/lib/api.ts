import { NextResponse } from "next/server"
import { AuthError, assertSameOrigin, checkSyncToken, requireUser } from "@/lib/auth"

/** Wraps a route handler for signed-in users: auth, same-origin check for writes, JSON errors. */
export function userRoute<C>(handler: (request: Request, user: string, context: C) => Promise<Response>) {
  return async (request: Request, context: C) => {
    try {
      if (request.method !== "GET" && request.method !== "HEAD") assertSameOrigin(request)
      const user = await requireUser()
      return await handler(request, user, context)
    } catch (err) {
      return errorResponse(err)
    }
  }
}

/** Wraps a route handler for the local outreach dashboard (Bearer SYNC_API_TOKEN). */
export function syncRoute<C>(handler: (request: Request, context: C) => Promise<Response>) {
  return async (request: Request, context: C) => {
    try {
      if (!checkSyncToken(request)) return NextResponse.json({ error: "Invalid or missing sync token" }, { status: 401 })
      return await handler(request, context)
    } catch (err) {
      return errorResponse(err)
    }
  }
}

export class BadRequest extends Error {}

function errorResponse(err: unknown) {
  if (err instanceof AuthError) return NextResponse.json({ error: err.message }, { status: 401 })
  if (err instanceof BadRequest) return NextResponse.json({ error: err.message }, { status: 400 })
  console.error(err)
  const message = err instanceof Error && /Configuration error/.test(err.message) ? err.message : "Server error"
  return NextResponse.json({ error: message }, { status: 500 })
}
