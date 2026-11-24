import { neon, type NeonQueryFunction } from "@neondatabase/serverless"
import { env } from "@/lib/env"

let client: NeonQueryFunction<false, false> | undefined

/** Neon HTTP client (one round trip per query; fits serverless functions). */
export function sql(): NeonQueryFunction<false, false> {
  if (!client) client = neon(env().DATABASE_URL)
  return client
}

export async function audit(actor: string, action: string, details?: unknown) {
  await sql()`INSERT INTO audit_log (actor, action, details) VALUES (${actor}, ${action}, ${JSON.stringify(details ?? null)}::jsonb)`
}
