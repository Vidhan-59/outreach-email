// Applies db/schema.sql to DATABASE_URL. Safe to re-run (all statements are IF NOT EXISTS).
// Usage: DATABASE_URL=... npm run db:migrate   (or put DATABASE_URL in .env.local)
import { readFileSync, existsSync } from "node:fs"
import { neon } from "@neondatabase/serverless"

if (!process.env.DATABASE_URL && existsSync(".env.local")) {
  for (const line of readFileSync(".env.local", "utf8").split(/\r?\n/)) {
    const m = line.match(/^\s*DATABASE_URL\s*=\s*(.+)\s*$/)
    if (m) process.env.DATABASE_URL = m[1].replace(/^["']|["']$/g, "")
  }
}
if (!process.env.DATABASE_URL) {
  console.error("DATABASE_URL is not set")
  process.exit(1)
}

const sql = neon(process.env.DATABASE_URL)
const statements = readFileSync(new URL("../db/schema.sql", import.meta.url), "utf8")
  .split(/;\s*(?:\r?\n|$)/)
  .map((s) => s.replace(/^\s*--.*$/gm, "").trim())
  .filter(Boolean)

for (const statement of statements) {
  await sql.query(statement)
}
console.log(`Applied ${statements.length} statements.`)
