"use client"

import { useState } from "react"

export default function LoginPage() {
  const [error, setError] = useState("")
  const [busy, setBusy] = useState(false)

  async function onSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault()
    setBusy(true)
    setError("")
    const form = new FormData(e.currentTarget)
    const res = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ email: form.get("email"), password: form.get("password") }),
    })
    if (res.ok) {
      window.location.href = "/"
      return
    }
    const data = (await res.json().catch(() => ({}))) as { error?: string }
    setError(data.error ?? "Sign-in failed")
    setBusy(false)
  }

  return (
    <div className="login">
      <form onSubmit={onSubmit} aria-label="Sign in">
        <h1>Procurement Contact Agent</h1>
        <p className="muted small" style={{ margin: 0 }}>Sheetal Aromatics · internal tool</p>
        <label>
          Username
          <input name="email" type="text" autoComplete="username" autoCapitalize="none" spellCheck={false} required />
        </label>
        <label>
          Password
          <input name="password" type="password" autoComplete="current-password" required />
        </label>
        {error && <div className="error" role="alert">{error}</div>}
        <button className="btn primary" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
      </form>
    </div>
  )
}
