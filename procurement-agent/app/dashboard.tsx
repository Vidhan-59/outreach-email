"use client"

import { useCallback, useEffect, useMemo, useRef, useState } from "react"

type Caps = {
  mode: "claude" | "rules"
  claude: boolean
  apollo: boolean
  prospeo: boolean
  hunter: boolean
  firecrawl: boolean
  extraMcp: string[]
  model: string
  effort: string
  sync: boolean
}
type Stats = { companies: number; companies_with_contacts: number; contacts: number; verified: number; credits_spent: number }
type Company = {
  id: string
  name: string
  domain: string
  country: string | null
  fit: number | null
  status: string
  contacts_found: number
  agent_notes: string | null
  last_error: string | null
  last_enriched_at: string | null
}
type Contact = {
  id: string
  company_id: string
  company: string
  country: string | null
  full_name: string | null
  title: string | null
  role_tier: number | null
  role_reason: string | null
  email: string
  email_source: string
  verification_status: string
  email_allowed: boolean
  suppressed: boolean
  source_url: string | null
  collected_at: string
}
type Job = { id: string; status: string; total: number; finished: number; contacts: number; credits: number; created_at: string; created_by: string; error: string | null }
type JobItem = { company_id: string; name: string; country: string | null; status: string; attempts: number; contacts_saved: number; credits: number; summary: string | null; error: string | null }

async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, init)
  if (res.status === 401) {
    window.location.href = "/login"
    throw new Error("Signed out")
  }
  const data = (await res.json().catch(() => ({}))) as T & { error?: string }
  if (!res.ok) throw new Error(data.error ?? `Request failed (${res.status})`)
  return data
}

const post = (body: unknown) => ({ method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })

const TIER: Record<number, string> = { 1: "Procurement", 2: "Technical", 3: "Owner / exec", 9: "Other" }

function statusPill(s: string) {
  const cls =
    s === "done" || s === "valid"
      ? "green"
      : s === "running" || s === "queued"
        ? "blue"
        : s === "failed" || s === "invalid"
          ? "red"
          : s === "no_contacts" || s === "accept_all" || s === "unknown"
            ? "amber"
            : ""
  return <span className={`pill ${cls}`}>{s.replace("_", " ")}</span>
}

export default function Dashboard({ user }: { user: string }) {
  const [caps, setCaps] = useState<Caps | null>(null)
  const [stats, setStats] = useState<Stats | null>(null)
  const [companies, setCompanies] = useState<Company[]>([])
  const [contacts, setContacts] = useState<Contact[]>([])
  const [jobs, setJobs] = useState<Job[]>([])
  const [activeJob, setActiveJob] = useState<{ items: JobItem[] } | null>(null)
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [filter, setFilter] = useState("")
  const [companyView, setCompanyView] = useState<"all" | "missing" | "found" | "failed">("all")
  const [message, setMessage] = useState<{ text: string; error?: boolean } | null>(null)
  const [busy, setBusy] = useState(false)
  const fileRef = useRef<HTMLInputElement>(null)

  const say = (text: string, error = false) => setMessage({ text, error })

  const refresh = useCallback(async () => {
    try {
      const [s, c, ct, j] = await Promise.all([
        api<{ capabilities: Caps; stats: Stats }>("/api/status"),
        api<{ companies: Company[] }>("/api/companies"),
        api<{ contacts: Contact[] }>("/api/contacts"),
        api<{ jobs: Job[] }>("/api/jobs"),
      ])
      setCaps(s.capabilities)
      setStats(s.stats)
      setCompanies(c.companies)
      setContacts(ct.contacts)
      setJobs(j.jobs)
      const running = j.jobs.find((x) => x.status === "running" || x.status === "queued")
      if (running) setActiveJob(await api<{ items: JobItem[] }>(`/api/jobs/${running.id}`))
      else setActiveJob(null)
    } catch (e) {
      say((e as Error).message, true)
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  const running = jobs.find((j) => j.status === "running" || j.status === "queued")
  useEffect(() => {
    if (!running) return
    const t = setInterval(() => void refresh(), 5000)
    return () => clearInterval(t)
  }, [running, refresh])

  const visibleCompanies = useMemo(() => {
    const q = filter.trim().toLowerCase()
    return companies.filter((c) => {
      if (companyView === "missing" && c.contacts_found > 0) return false
      if (companyView === "found" && c.contacts_found === 0) return false
      if (companyView === "failed" && c.status !== "failed") return false
      return !q || [c.id, c.name, c.domain, c.country ?? ""].some((v) => v.toLowerCase().includes(q))
    })
  }, [companies, filter, companyView])

  async function upload(file: File) {
    setBusy(true)
    try {
      const form = new FormData()
      form.set("file", file)
      const r = await api<{ written: number; skipped: number }>("/api/companies", { method: "POST", body: form })
      say(`Imported ${r.written} companies${r.skipped ? ` (${r.skipped} skipped: no usable website)` : ""}.`)
      await refresh()
    } catch (e) {
      say((e as Error).message, true)
    } finally {
      setBusy(false)
      if (fileRef.current) fileRef.current.value = ""
    }
  }

  async function startJob(scope: "missing" | "selected" | "all") {
    const count = scope === "selected" ? selected.size : scope === "missing" ? companies.filter((c) => c.contacts_found === 0).length : companies.length
    if (!count) return say("No companies to process.", true)
    if (!confirm(`Find procurement contacts for ${count} companies? This uses Claude and provider credits (capped per company and per job).`)) return
    setBusy(true)
    try {
      const r = await api<{ jobId: number; total: number }>("/api/jobs", post({ scope, companyIds: [...selected] }))
      say(`Job #${r.jobId} started for ${r.total} companies. Progress updates every few seconds.`)
      setSelected(new Set())
      await refresh()
    } catch (e) {
      say((e as Error).message, true)
    } finally {
      setBusy(false)
    }
  }

  async function cancelJob(id: string) {
    if (!confirm("Cancel this job? Companies already in progress will finish; the rest are skipped.")) return
    await api(`/api/jobs/${id}`, post({ action: "cancel" })).catch((e) => say((e as Error).message, true))
    await refresh()
  }

  async function suppress(c: Contact) {
    if (!confirm(`Mark ${c.email} as do-not-contact? It will never be collected or exported again.`)) return
    await api(`/api/contacts/${c.id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ suppressed: true }) }).catch(
      (e) => say((e as Error).message, true),
    )
    await refresh()
  }

  async function erase(c: Contact) {
    if (!confirm(`Delete all data for ${c.email} (erasure request)? The address stays on the do-not-contact list.`)) return
    await api(`/api/contacts/${c.id}`, { method: "DELETE" }).catch((e) => say((e as Error).message, true))
    await refresh()
  }

  async function logout() {
    await fetch("/api/auth/logout", { method: "POST" })
    window.location.href = "/login"
  }

  const toggle = (id: string) =>
    setSelected((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  const missingProviders = caps && !caps.apollo && !caps.prospeo && !caps.hunter
  const runningJob = running

  return (
    <>
      <header className="topbar">
        <div>
          <strong>Procurement Contact Agent</strong>
          <small>Finds and verifies buyer contacts at your target companies</small>
        </div>
        <div className="right">
          <span>{user}</span>
          <button className="btn small" onClick={logout}>
            Sign out
          </button>
        </div>
      </header>

      <main>
        {message && (
          <div className={message.error ? "error" : "notice"} role="status">
            {message.text}{" "}
            <button className="btn small" onClick={() => setMessage(null)} aria-label="Dismiss">
              ✕
            </button>
          </div>
        )}
        {caps && caps.mode === "claude" && !caps.claude && <div className="error">ENRICH_MODE is claude but ANTHROPIC_API_KEY is not set.</div>}
        {missingProviders && <div className="error">No data provider is configured. Add APOLLO_API_KEY, PROSPEO_API_KEY or HUNTER_API_KEY.</div>}

        <section className="kpis" aria-label="Summary">
          <div className="kpi"><div className="v">{stats?.companies ?? "–"}</div><div className="l">Companies</div></div>
          <div className="kpi"><div className="v">{stats?.companies_with_contacts ?? "–"}</div><div className="l">Companies with contacts</div></div>
          <div className="kpi"><div className="v">{stats?.contacts ?? "–"}</div><div className="l">Contacts</div></div>
          <div className="kpi"><div className="v">{stats?.verified ?? "–"}</div><div className="l">Verified emails</div></div>
          <div className="kpi"><div className="v">{stats ? Math.round(stats.credits_spent) : "–"}</div><div className="l">Provider credits used (est.)</div></div>
        </section>

        <div className="grid-2">
          <section className="card">
            <h2>1. Companies</h2>
            <p className="muted small" style={{ marginTop: 0 }}>
              Upload <code>outreach-master.xlsx</code> (Mailing List sheet) or any .xlsx/.csv with Company and Website columns, or push them
              from the local outreach dashboard.
            </p>
            <div className="row">
              <input ref={fileRef} type="file" accept=".xlsx,.csv" aria-label="Company file" onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} disabled={busy} />
            </div>
          </section>

          <section className="card">
            <h2>2. Find contacts</h2>
            <div className="row">
              <button className="btn primary" disabled={busy || Boolean(runningJob)} onClick={() => startJob("missing")}>
                Companies without contacts
              </button>
              <button className="btn" disabled={busy || Boolean(runningJob) || !selected.size} onClick={() => startJob("selected")}>
                Selected ({selected.size})
              </button>
              <button className="btn" disabled={busy || Boolean(runningJob)} onClick={() => startJob("all")}>
                Re-run all
              </button>
              <a className="btn" href="/api/export">
                ⬇ Download Excel
              </a>
            </div>
            {caps && (
              <p className="muted small">
                {caps.mode === "claude" ? `Model ${caps.model} (${caps.effort})` : "Rule-based mode (no AI model)"} · Sources:{" "}
                {[caps.apollo && "Apollo", caps.prospeo && "Prospeo", caps.hunter && "Hunter", caps.mode === "claude" && caps.firecrawl && "Firecrawl MCP", ...(caps.mode === "claude" ? caps.extraMcp : [])]
                  .filter(Boolean)
                  .join(", ") || "none"}
                {caps.sync ? " · Local sync on" : " · Local sync off (set SYNC_API_TOKEN)"}
              </p>
            )}
          </section>
        </div>

        {runningJob && (
          <section className="card" aria-live="polite">
            <div className="row" style={{ justifyContent: "space-between" }}>
              <h2 style={{ margin: 0 }}>
                Job #{runningJob.id}: {runningJob.finished}/{runningJob.total} companies · {runningJob.contacts} contacts · {Math.round(runningJob.credits)} credits
              </h2>
              <button className="btn small warn" onClick={() => cancelJob(runningJob.id)}>
                Cancel job
              </button>
            </div>
            <div className="progress" style={{ margin: "12px 0" }}>
              <div style={{ width: `${runningJob.total ? (runningJob.finished / runningJob.total) * 100 : 0}%` }} />
            </div>
            <div className="table-wrap" style={{ maxHeight: 260 }}>
              <table>
                <thead>
                  <tr><th>Company</th><th>Status</th><th>Contacts</th><th>Credits</th><th>Notes</th></tr>
                </thead>
                <tbody>
                  {(activeJob?.items ?? []).map((i) => (
                    <tr key={i.company_id}>
                      <td>{i.name} <span className="muted small">{i.company_id}</span></td>
                      <td>{statusPill(i.status)}{i.attempts > 1 ? <span className="muted small"> try {i.attempts}</span> : null}</td>
                      <td>{i.contacts_saved}</td>
                      <td>{i.credits}</td>
                      <td className="wrap small">{i.error ?? i.summary ?? ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        <section className="card">
          <div className="row" style={{ justifyContent: "space-between", marginBottom: 10 }}>
            <h2 style={{ margin: 0 }}>Contacts found ({contacts.filter((c) => !c.suppressed).length})</h2>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>Company</th><th>Name</th><th>Title</th><th>Role</th><th>Email</th><th>Verified</th><th>Cold email</th><th>Source</th><th>Why</th><th></th></tr>
              </thead>
              <tbody>
                {contacts.map((c) => (
                  <tr key={c.id} style={c.suppressed ? { opacity: 0.45 } : undefined}>
                    <td>{c.company}<div className="muted small">{c.country}</div></td>
                    <td>{c.full_name ?? "—"}</td>
                    <td>{c.title ?? "—"}</td>
                    <td><span className={`pill ${c.role_tier === 1 ? "green" : c.role_tier === 2 ? "blue" : ""}`}>{TIER[c.role_tier ?? 9]}</span></td>
                    <td><a href={`mailto:${c.email}`}>{c.email}</a></td>
                    <td>{statusPill(c.verification_status)}</td>
                    <td>{c.suppressed ? <span className="pill red">suppressed</span> : c.email_allowed ? "Yes" : <span className="pill red">No</span>}</td>
                    <td className="small">{c.source_url ? <a href={c.source_url} target="_blank" rel="noopener noreferrer">{c.email_source}</a> : c.email_source}</td>
                    <td className="wrap small">{c.role_reason}</td>
                    <td>
                      {!c.suppressed && (
                        <button className="btn small" onClick={() => suppress(c)} title="Opt-out / do not contact">
                          Suppress
                        </button>
                      )}{" "}
                      <button className="btn small warn" onClick={() => erase(c)} title="Erasure request: delete data">
                        Delete
                      </button>
                    </td>
                  </tr>
                ))}
                {!contacts.length && (
                  <tr><td colSpan={10} className="muted">No contacts yet. Import companies and start a job.</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </section>

        <section className="card">
          <div className="row" style={{ justifyContent: "space-between", marginBottom: 10 }}>
            <h2 style={{ margin: 0 }}>Companies ({companies.length})</h2>
            <div className="row">
              <select value={companyView} onChange={(e) => setCompanyView(e.target.value as typeof companyView)} aria-label="Show">
                <option value="all">All</option>
                <option value="missing">Without contacts</option>
                <option value="found">With contacts</option>
                <option value="failed">Failed</option>
              </select>
              <input type="search" placeholder="Search…" value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Search companies" />
            </div>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>
                    <input
                      type="checkbox"
                      aria-label="Select all shown"
                      checked={visibleCompanies.length > 0 && visibleCompanies.every((c) => selected.has(c.id))}
                      onChange={(e) => setSelected(e.target.checked ? new Set(visibleCompanies.map((c) => c.id)) : new Set())}
                    />
                  </th>
                  <th>ID</th><th>Company</th><th>Country</th><th>Fit</th><th>Status</th><th>Contacts</th><th>Agent notes</th>
                </tr>
              </thead>
              <tbody>
                {visibleCompanies.map((c) => (
                  <tr key={c.id}>
                    <td><input type="checkbox" checked={selected.has(c.id)} onChange={() => toggle(c.id)} aria-label={`Select ${c.name}`} /></td>
                    <td className="muted">{c.id}</td>
                    <td>{c.name}<div className="muted small">{c.domain}</div></td>
                    <td>{c.country}</td>
                    <td>{c.fit ?? ""}</td>
                    <td>{statusPill(c.status)}</td>
                    <td>{c.contacts_found}</td>
                    <td className="wrap small">{c.last_error ?? c.agent_notes ?? ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>

        <section className="card">
          <h2>Recent jobs</h2>
          <div className="table-wrap" style={{ maxHeight: 240 }}>
            <table>
              <thead><tr><th>Job</th><th>Status</th><th>Progress</th><th>Contacts</th><th>Credits</th><th>Started by</th><th>When</th></tr></thead>
              <tbody>
                {jobs.map((j) => (
                  <tr key={j.id}>
                    <td>#{j.id}</td>
                    <td>{statusPill(j.status)}{j.error ? <div className="small muted">{j.error}</div> : null}</td>
                    <td>{j.finished}/{j.total}</td>
                    <td>{j.contacts}</td>
                    <td>{Math.round(j.credits)}</td>
                    <td className="small">{j.created_by}</td>
                    <td className="small muted">{new Date(j.created_at).toLocaleString()}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </main>
    </>
  )
}
