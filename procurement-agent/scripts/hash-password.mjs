// Prints a scrypt hash for AUTH_USERS.  Usage: npm run hash-password -- "your password"
import { scryptSync, randomBytes } from "node:crypto"

const password = process.argv[2]
if (!password || password.length < 10) {
  console.error('Usage: npm run hash-password -- "a password of at least 10 characters"')
  process.exit(1)
}
const N = 16384, r = 8, p = 1
const salt = randomBytes(16)
const hash = scryptSync(password, salt, 32, { N, r, p, maxmem: 64 * 1024 * 1024 })
console.log(`scrypt$${N}$${r}$${p}$${salt.toString("base64")}$${hash.toString("base64")}`)
