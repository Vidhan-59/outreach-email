/* Sheetal Aromatics outreach dashboard. Talks to the local app (python -m outreach) over /api/*.
   Emails are sent from the user's own mailbox; this page composes them and records what was sent. */
"use strict";

/* ------------------------------------------------------------------ constants */
const SENDERS = {
  Vidhan: { name: "Vidhan Shah", phone: "+91 94260 05911" },
  Shailesh: { name: "Shailesh Shah", phone: "+91 98241 69906" },
};
const COMPANY = {
  email: "info@sheetalaromatics.com",
  site: "www.sheetalaromatics.com",
  address: "A/7, Tirth Industrial Park 3A, Old Ahmedabad Bhavnagar Highway, Paldi Kankaj, Tal. Daskroi, Ahmedabad 382425, Gujarat, India",
};
const SUPPRESSED = ["Bounced", "Unsubscribed", "Do not email", "Replied - not interested"];
const EUROPE = ["EU", "UK", "Europe (non-EU)"];
const MAIL_SERVER_OK = ["OK", "valid"];
const CONSENT = "Email (consent request)";
const MAILTO_LIMIT = 1800;      // Windows mail handlers cut longer mailto: links

const store = {   // per-browser conveniences; the page works without them (private windows, blocked storage)
  get(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* ignore */ } },
};
const PAGE_SIZES = [25, 50, 100];
const localToday = () => { const d = new Date(); return new Date(d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10); };

const state = {
  rows: [], hiddenNoEmail: 0, emailFinder: null, options: {}, products: {}, today: localToday(), agent: false,
  view: "today", sort: {}, selected: null, drawerDirty: false,
  page: {}, pageSize: PAGE_SIZES.includes(Number(store.get("pageSize"))) ? Number(store.get("pageSize")) : 25,
  activityPage: 1, historyPage: 1, historyRuns: [],
  sender: SENDERS[store.get("sender")] ? store.get("sender") : "Vidhan",
  search: null, wasRunning: false, pollTimer: null, driving: false, adoptOnLoad: true, prompt: null,
};

const notSent = (r) => (r["Send status"] || "Not sent") === "Not sent";
/** New today: found by today's search, or an older company whose email was found today. */
const newToday = (r) => r["Added on"] === state.today || r["Email added"] === state.today;
const step = (r) => Number(r["Sequence step"] || 0);
const consentOnly = (r) => r.Channel === CONSENT && r["Replied?"] !== "Yes";
const daysAgo = (iso) => (iso ? Math.round((new Date(state.today) - new Date(iso)) / 86400000) : Infinity);

/** Can this lead be emailed now? {ok, why} */
function canSend(r) {
  if (!r["Primary email"]) return { ok: false, why: "No email address yet" };
  if (r["OK to cold email"] === "No") return { ok: false, why: "No cold email in this country (use LinkedIn / phone)" };
  if (SUPPRESSED.includes(r["Send status"])) return { ok: false, why: `Status: ${r["Send status"]}` };
  if (consentOnly(r) && step(r) >= 1) return { ok: false, why: "Consent request already sent (POPIA): wait for a yes" };
  if (step(r) >= 3) return { ok: false, why: "All 3 emails sent" };
  return { ok: true, why: "" };
}

const VIEWS = [
  { id: "today", label: "Today's leads", test: newToday, badge: (r) => notSent(r), sort: ["Fit (1-5)", "desc"] },
  { id: "ready", label: "Ready to send", test: (r) => notSent(r) && String(r["Next action"] || "").startsWith("Ready to email") && canSend(r).ok, sort: ["Fit (1-5)", "desc"] },
  { id: "followup", label: "Follow-ups due", test: (r) => r["Next follow-up"] && r["Next follow-up"] <= state.today, sort: ["_when", "asc"] },
  { id: "sequence", label: "In sequence", test: (r) => /^(Sent|Queued)/.test(r["Send status"] || ""), sort: ["_when", "desc"] },
  { id: "replies", label: "Replies", test: (r) => String(r["Send status"] || "").startsWith("Replied"), sort: ["_when", "desc"] },
  { id: "all", label: "All leads", test: () => true, sort: ["ID", "asc"] },
  { id: "searches", label: "Searches", special: true, sep: true },
  { id: "activity", label: "Activity", special: true },
];
const viewOf = (id) => VIEWS.find((v) => v.id === id);

/* ------------------------------------------------------------------ helpers */
const $ = (s) => document.querySelector(s);
const $$ = (s) => document.querySelectorAll(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const fmtDate = (iso) => (iso ? new Date(String(iso).slice(0, 10) + "T00:00:00").toLocaleDateString("en-GB", { day: "2-digit", month: "short" }) : "");
function fmtWhen(isoDateTime) {
  if (!isoDateTime) return "";
  const d = new Date(isoDateTime);
  const day = isoDateTime.slice(0, 10) === state.today ? "today" : daysAgo(isoDateTime.slice(0, 10)) === -1 ? "tomorrow" : fmtDate(isoDateTime);
  return `${day} at ${d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}`;
}

function toast(msg, { error = false, action = null, ms } = {}) {
  msg = String(msg ?? "");
  if (msg.length > 300) msg = msg.slice(0, 299) + "…";       // never a screen-filling message
  const t = $("#toast");
  t.innerHTML = `<span>${esc(msg)}</span>` + (action ? `<button type="button">${esc(action.label)}</button>` : "");
  if (action) t.querySelector("button").onclick = () => { t.className = "toast"; action.fn(); };
  t.className = "toast show" + (error ? " error" : "");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.className = "toast"), ms || (error ? 7000 : action ? 6000 : 2600));
}

async function api(path, body) {
  const res = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && path !== "/api/login") { showLogin(); throw new Error("Please log in."); }
  if (!res.ok && res.status !== 409) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

/* ------------------------------------------------------------------ online login (Vercel) */
function showLogin(message = "") {
  const d = $("#login");
  $("#login-error").textContent = message;
  if (!d.open) d.showModal();
  $("#login-password").focus();
}

$("#login").addEventListener("cancel", (e) => e.preventDefault());       // Esc must not skip the login
$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#login-submit").disabled = true;
  try {
    const res = await fetch("/api/login", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: $("#login-password").value }) });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) return showLogin(data.error || `Login failed (${res.status})`);
    $("#login-password").value = "";
    $("#login").close();
    load({ keepDrawer: false });
    loadSearch();
  } finally {
    $("#login-submit").disabled = false;
  }
});

async function logout() {
  await fetch("/api/logout", { method: "POST" }).catch(() => {});
  location.reload();
}

/** Online: replace the workbook with an edited copy (the current one is kept as a backup). */
async function uploadWorkbook(file) {
  if (!file) return;
  if (!confirm(`Replace the online workbook with "${file.name}"?\n\nChanges made in the dashboard since you downloaded it will be lost (the current version is kept as a backup).`)) return;
  try {
    const res = await fetch("/api/workbook", { method: "POST", headers: { "Content-Type": file.type || "application/octet-stream" }, body: file });
    const data = await res.json().catch(() => ({}));
    if (res.status === 401) return showLogin();
    if (!res.ok) throw new Error(data.error || `Upload failed (${res.status})`);
    toast(`Workbook uploaded: ${data.rows} rows`);
    await load();
  } catch (e) {
    toast(e.message, { error: true });
  } finally {
    $("#upload-file").value = "";
  }
}

/** An http(s) URL from a workbook cell, or "" (blocks javascript: and other schemes; adds https:// if missing). */
function safeUrl(v) {
  const s = String(v || "").trim();
  if (!s) return "";
  const withScheme = /^[a-z][a-z0-9+.-]*:/i.test(s) ? s : `https://${s.replace(/^\/+/, "")}`;
  try {
    const u = new URL(withScheme);
    return u.protocol === "http:" || u.protocol === "https:" ? u.href : "";
  } catch { return ""; }
}

async function copyText(text, label = "Copied") {
  try { await navigator.clipboard.writeText(text); toast(label); } catch { toast("Couldn't copy: select and copy by hand", { error: true }); }
}

function statusPill(r) {
  const s = r["Send status"] || "Not sent";
  let cls = "";
  if (s === "Replied - interested") cls = "green";
  else if (s.startsWith("Sent") || s === "Queued") cls = "blue";
  else if (s === "Replied - not now") cls = "amber";
  else if (["Bounced", "Unsubscribed", "Do not email", "Replied - not interested"].includes(s)) cls = "red";
  if (s === "Not sent" && newToday(r)) return `<span class="pill new">New</span>`;
  return `<span class="pill ${cls}">${esc(s)}</span>`;
}

function productChips(r, max = 3) {
  const list = String(r["Recommended products"] || "").split(",").map((s) => s.trim()).filter(Boolean);
  if (!list.length) return `<span class="muted">—</span>`;
  const shown = list.slice(0, max).map((p) => `<span class="chip">${esc(p)}</span>`).join("");
  return `<div class="chips">${shown}${list.length > max ? `<span class="chip more">+${list.length - max}</span>` : ""}</div>`;
}

/** The date that matters for this row in the current view. */
function when(r) {
  const fu = r["Next follow-up"];
  if (fu && (state.view === "followup" || state.view === "sequence")) return { sort: fu, html: fu <= state.today ? `<span class="due">follow-up ${fmtDate(fu)}</span>` : `<span class="muted">follow-up ${fmtDate(fu)}</span>` };
  if (String(r["Send status"] || "").startsWith("Replied")) return { sort: r["Reply date"] || "", html: `<span class="muted">replied ${fmtDate(r["Reply date"])}</span>` };
  if (r["Last sent"]) return { sort: r["Last sent"], html: `<span class="muted">sent ${fmtDate(r["Last sent"])}</span>` };
  if (r["Added on"]) return { sort: r["Added on"], html: `<span class="muted">added ${r["Added on"] === state.today ? "today" : fmtDate(r["Added on"])}</span>` };
  return { sort: "", html: "" };
}

/* ------------------------------------------------------------------ loading */
async function load({ keepDrawer = true } = {}) {
  try {
    const data = await api("/api/data");
    const withEmail = data.rows.filter((r) => String(r["Primary email"] || "").trim());
    Object.assign(state, { rows: withEmail, hiddenNoEmail: data.rows.length - withEmail.length, emailFinder: data.email_finder,
      options: data.options, products: data.products || {}, today: data.today, agent: data.agent, cloud: !!data.cloud });
    const fileTools = `<a class="btn small ghost" href="/api/workbook" download>⇩ Download Excel</a>` +
      (data.cloud ? ` <button class="btn small ghost" id="upload-xlsx">⇧ Upload Excel</button> <button class="btn small ghost" id="logout">Log out</button>` : "");
    $("#foot").innerHTML = `<span>${data.cloud ? "" : "Excel: "}${esc(data.file)} · saved ${esc(data.modified)}</span><span>${fileTools}</span>` +
      (data.agent ? `<span><button class="btn small ghost" id="agent-push">⇪ Push companies to agent</button> <button class="btn small ghost" id="agent-pull">⇩ Pull agent contacts</button></span>` : "");
    if (data.agent) wireAgentButtons();
    if (data.cloud) {
      $("#upload-xlsx").onclick = () => $("#upload-file").click();
      $("#logout").onclick = logout;
      $("#refresh").title = "Reload";
    }
    buildFilters();
    render();
    if (keepDrawer && state.selected && !state.drawerDirty) {
      const lead = state.rows.find((r) => r.ID === state.selected);
      if (lead) openDrawer(lead);
    }
  } catch (e) {
    toast(e.message, { error: true });
  }
}

async function loadSearch() {
  try {
    const s = await api("/api/search");
    state.search = s;
    renderSearchStatus();
    // A search that no page is running (the page was closed, or it was just started elsewhere): run it from here.
    if (s.running && s.job && (s.job.paused || state.adoptOnLoad) && !state.driving) driveSearch(s.job.id);
    state.adoptOnLoad = false;
    if (state.wasRunning && !s.running) {
      await load();
      const r = s.last_result;
      if (s.last_error) toast(`Lead search stopped: ${s.last_error.message}`, { error: true });
      else if (r) toast(`${leadsFound(r)} new leads ready to email`, { action: { label: "View", fn: () => setView("today") } });
    }
    const changed = state.wasRunning !== s.running;
    state.wasRunning = s.running;
    if (state.view === "searches") renderSearches({ refetch: changed });
  } catch { /* the app may be restarting; try again on the next tick */ }
  clearTimeout(state.pollTimer);
  state.pollTimer = setTimeout(loadSearch, state.search?.running && !state.driving ? 5000 : 60000);
}

/* ------------------------------------------------------------------ search status (top bar) */
/** Leads a search produced: new companies plus emails found for companies already on file. */
const leadsFound = (r) => (r.added || 0) + (r.emails_found || 0);
function renderSearchStatus() {
  const s = state.search;
  const el = $("#search-status");
  const bar = $("#progress");
  if (!s) return;
  el.className = "search-status" + (s.running ? " running" : s.last_error ? " error" : "");
  $("#find-now").disabled = s.running;
  if (s.running) {
    const p = s.progress || {};
    const count = p.total ? ` (${p.done || 0}/${p.total})` : "";
    const note = s.job?.note ? ` · ${s.job.note}` : s.job?.paused && !state.driving ? " · paused" : "";
    el.innerHTML = `<span class="dot"></span><span>Finding leads · ${esc((p.phase || "starting") + count + note)}</span>
      <button class="btn small ghost" id="stop-search" type="button">Stop</button>`;
    $("#stop-search").onclick = stopSearch;
    bar.hidden = false;
    const pct = p.total ? Math.max(4, Math.round((100 * (p.done || 0)) / p.total)) : null;
    bar.classList.toggle("indeterminate", pct === null);
    $("#progress-bar").style.width = pct === null ? "" : pct + "%";
    return;
  }
  bar.hidden = true;
  const r = s.last_result;
  if (s.last_error) el.innerHTML = `<span class="dot"></span><span>Last search stopped: ${esc(s.last_error.message)}</span>`;
  else if (r && r.date === state.today) el.innerHTML = `<span class="dot"></span><span>${leadsFound(r)} new leads today${r.cluster ? ` · ${esc(r.cluster.name)}` : ""}</span>`;
  else el.innerHTML = `<span class="dot"></span><span>Click Find leads to search for new buyers</span>`;
}

/* ------------------------------------------------------------------ Find leads (no schedule: on demand) */
function findNow() {
  const s = state.search;
  if (!s) return;
  if (s.running) return toast("A search is already running");
  const groups = (s.clusters || []).filter((c) => c.enabled);
  const sel = $("#s-cluster");
  sel.innerHTML = groups.map((c) => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join("");
  if (s.next_search?.cluster) sel.value = s.next_search.cluster.id;
  $("#s-market").innerHTML = (s.markets || []).map((m) => `<option>${esc(m)}</option>`).join("");
  if (s.next_search?.markets?.length) $("#s-market").value = s.next_search.markets[0];
  $("#s-emails-n").textContent = state.emailFinder?.waiting ?? 0;
  $("#s-answer").value = "";
  state.prompt = null;
  const updateCrawler = () => {
    const n = (s.seeds || {})[sel.value] || 0;
    $("#s-crawler").disabled = !n;
    $("#s-crawler-note").textContent = n ? `${n} directories on file for this group; each search reads up to 4 of them.`
      : "No directories are set up for this group yet: use 'Search with my Claude'.";
  };
  const prefetch = () => {             // ready before the click, so copying stays part of the click
    state.prompt = null;
    api(`/api/search/prompt?cluster=${encodeURIComponent(sel.value)}&market=${encodeURIComponent($("#s-market").value)}`)
      .then((p) => { state.prompt = p; }).catch((e) => toast(e.message, { error: true }));
  };
  sel.onchange = () => { updateCrawler(); prefetch(); };
  $("#s-market").onchange = prefetch;
  updateCrawler();
  prefetch();
  $("#find").showModal();
}

async function copyPromptAndOpenClaude() {
  const p = state.prompt;
  if (!p) return toast("The prompt is still loading: try again in a second");
  try {
    await navigator.clipboard.writeText(p.prompt);
  } catch {
    return toast("Couldn't copy the prompt: allow clipboard access and try again", { error: true });
  }
  window.open(p.claude_url, "_blank", "noopener");
  toast(`Prompt copied (${p.cluster.name}, ${p.market}): paste it into Claude, then paste Claude's answer back here`, { ms: 8000 });
}

async function startSearch(mode) {
  const body = { mode, cluster: $("#s-cluster").value, market: $("#s-market").value, find_emails: $("#s-emails").checked };
  if (mode === "claude") {
    body.answer = $("#s-answer").value.trim();
    if (!body.answer) return toast("Paste Claude's answer first", { error: true });
  }
  try {
    const { job } = await api("/api/search/start", body);
    $("#find").close();
    toast("Search started: keep the dashboard open while it runs");
    driveSearch(job.id);
  } catch (e) {
    toast(e.message, { error: true });
  }
}

/** Runs the search one short step at a time (each well under a minute) until it is done. */
async function driveSearch(id) {
  if (state.driving) return;
  state.driving = true;
  state.wasRunning = true;
  try {
    for (;;) {
      const res = await fetch("/api/search/step", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ id }) });
      if (res.status === 409) break;                         // another page is running it
      if (res.status === 401) { showLogin(); break; }
      const data = await res.json().catch(() => ({}));
      if (!res.ok) { toast(data.error || `Search step failed (${res.status})`, { error: true }); break; }
      const job = data.job;
      if (state.search) {
        state.search.job = job;
        state.search.running = job.status === "running";
        state.search.progress = { phase: job.label, done: job.done, total: job.total };
        renderSearchStatus();
      }
      if (job.status !== "running") break;
      if (job.note) await new Promise((r) => setTimeout(r, 8000));       // e.g. Excel holds the file: wait, retry
    }
  } catch {
    toast("Lost the connection: the search continues when the dashboard is open again", { error: true });
  } finally {
    state.driving = false;
    loadSearch();
  }
}

async function stopSearch() {
  if (!confirm("Stop this search? Leads already added stay in the list.")) return;
  try { await api("/api/search/stop", {}); } catch (e) { toast(e.message, { error: true }); }
  loadSearch();
}

/* ------------------------------------------------------------------ filters */
function fillSelect(el, values, allLabel) {
  const current = el.value;
  el.innerHTML = `<option value="">${allLabel}</option>` + values.map((v) => `<option>${esc(v)}</option>`).join("");
  if (values.includes(current)) el.value = current;
}
function buildFilters() {
  const uniq = (k) => [...new Set(state.rows.map((r) => r[k]).filter(Boolean))].sort();
  fillSelect($("#f-country"), uniq("Country"), "All countries");
  fillSelect($("#f-group"), uniq("Segment"), "All product groups");
  fillSelect($("#f-status"), state.options.status || [], "Any status");
}

function filtered() {
  const view = viewOf(state.view);
  const q = $("#f-search").value.trim().toLowerCase();
  const country = $("#f-country").value, group = $("#f-group").value, status = $("#f-status").value;
  const fit = Number($("#f-fit").value || 0);
  let rows = state.rows.filter(view.test);
  if (q) rows = rows.filter((r) => ["ID", "Company", "Primary email", "Country", "City", "Recommended products", "Notes", "Industry"].some((k) => String(r[k] || "").toLowerCase().includes(q)));
  if (country) rows = rows.filter((r) => r.Country === country);
  if (group) rows = rows.filter((r) => r.Segment === group);
  if (status && state.view === "all") rows = rows.filter((r) => (r["Send status"] || "Not sent") === status);
  if (fit) rows = rows.filter((r) => Number(r["Fit (1-5)"] || 0) >= fit);
  const [key, dir] = state.sort[state.view] || view.sort;
  const val = (r) => (key === "_when" ? when(r).sort : r[key] ?? "");
  rows.sort((a, b) => {
    const x = val(a), y = val(b);
    const c = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true });
    return dir === "asc" ? c : -c;
  });
  if (state.view === "today") rows.sort((a, b) => notSent(b) - notSent(a)); // unsent first, done ones below
  return rows;
}

/* ------------------------------------------------------------------ rendering */
function setView(id) {
  state.view = id;
  history.replaceState(null, "", `#${id}`);
  render();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function renderKpis() {
  const r = state.rows;
  const count = (id) => r.filter(viewOf(id).test).length;
  const newToday = r.filter((x) => x["Added on"] === state.today);
  const sentWeek = r.filter((x) => x["Last sent"] && daysAgo(x["Last sent"]) <= 6).length;
  const kpis = [
    ["today", `${newToday.filter(notSent).length}<small style="font-size:14px;opacity:.75"> / ${newToday.length}</small>`, "New today (to send / found)", "highlight"],
    ["ready", count("ready"), "Ready to send"],
    ["followup", count("followup"), "Follow-ups due", count("followup") ? "alert" : ""],
    ["sequence", sentWeek, "Emails sent, last 7 days"],
    ["replies", count("replies"), "Replies"],
    ["replies", r.filter((x) => x["Send status"] === "Replied - interested").length, "Interested"],
  ];
  $("#kpis").innerHTML = kpis.map(([view, v, label, cls]) =>
    `<button class="kpi ${cls || ""}" data-view="${view}"><div class="v">${v}</div><div class="l">${esc(label)}</div></button>`).join("");
}

function renderTabs() {
  $("#tabs").innerHTML = VIEWS.map((v) => {
    const n = v.special ? "" : `<span class="badge">${state.rows.filter((r) => v.test(r) && (v.badge ? v.badge(r) : true)).length}</span>`;
    return `<button class="tab${v.sep ? " sep" : ""}" role="tab" data-view="${v.id}" aria-selected="${state.view === v.id}">${esc(v.label)}${n}</button>`;
  }).join("");
}

function rowActions(r) {
  if (!r.ID) return `<span class="muted" title="Restart the app to give this row an ID">—</span>`;
  const c = canSend(r);
  if (!c.ok) return `<span class="muted" title="${esc(c.why)}">—</span>`;
  const label = step(r) === 0 ? "Compose" : `Follow-up ${step(r)}`;
  return `<div class="row-actions">
    <button class="btn small" data-compose="${esc(r.ID)}">${label}</button>
    <button class="btn small primary" data-sent="${esc(r.ID)}" title="I've sent it from my mailbox">✓ Sent</button></div>`;
}

/* ------------------------------------------------------------------ pagination */
/** Renders a pager into `el`. onGo(page) and onSize(size) are called on clicks. */
function renderPager(el, { total, page, size, onGo, onSize, sizes = PAGE_SIZES, noun = "leads" }) {
  const pages = Math.max(1, Math.ceil(total / size));
  if (!total) { el.hidden = true; el.innerHTML = ""; return; }
  el.hidden = false;
  const from = (page - 1) * size + 1, to = Math.min(total, page * size);
  const nums = [];
  for (let n = 1; n <= pages; n++) {
    if (n === 1 || n === pages || Math.abs(n - page) <= 1 || (page <= 3 && n <= 4) || (page >= pages - 2 && n >= pages - 3)) nums.push(n);
    else if (nums.at(-1) !== "…") nums.push("…");
  }
  const btn = (n, label, aria, disabled = false) =>
    `<button type="button" class="pg" data-page="${n}" ${disabled ? "disabled" : ""} aria-label="${aria}"${n === page && !label ? ' aria-current="page"' : ""}>${label || n}</button>`;
  el.innerHTML = `
    <span class="pager-info">${from}–${to} of ${total} ${noun}</span>
    <span class="pager-pages">${pages > 1 ? btn(page - 1, "‹ Prev", "Previous page", page === 1) +
      nums.map((n) => (n === "…" ? `<span class="gap">…</span>` : btn(n, "", `Page ${n}`))).join("") +
      btn(page + 1, "Next ›", "Next page", page === pages) : ""}</span>
    ${onSize ? `<label class="pager-size">Rows <select aria-label="Rows per page">${sizes.map((n) => `<option ${n === size ? "selected" : ""}>${n}</option>`).join("")}</select></label>` : ""}`;
  el.querySelectorAll("[data-page]").forEach((b) => (b.onclick = () => onGo(Number(b.dataset.page))));
  if (onSize) el.querySelector("select").onchange = (e) => onSize(Number(e.target.value));
}

/** Clamps a page number to the pages that exist. */
const clampPage = (page, total, size) => Math.min(Math.max(1, page || 1), Math.max(1, Math.ceil(total / size)));

function scrollToTable(sel) {
  const top = $(sel).getBoundingClientRect().top + window.scrollY - 70;
  if (window.scrollY > top) window.scrollTo({ top, behavior: "smooth" });
}

function renderTable() {
  const all = filtered();
  const view = viewOf(state.view);
  const size = state.pageSize;
  const page = (state.page[state.view] = clampPage(state.page[state.view], all.length, size));
  const rows = all.slice((page - 1) * size, page * size);
  $("#row-count").textContent = `${all.length} lead${all.length === 1 ? "" : "s"}`;
  const [key, dir] = state.sort[state.view] || view.sort;
  $$("#leads th[data-sort]").forEach((th) => {
    th.classList.toggle("sorted", th.dataset.sort === key);
    th.classList.toggle("asc", th.dataset.sort === key && dir === "asc");
  });
  $("#leads tbody").innerHTML = rows.map((r) => {
    const done = state.view === "today" && !notSent(r);
    return `<tr data-id="${esc(r.ID)}" class="${state.selected === r.ID ? "selected" : ""}${done ? " done" : ""}">
      <td><span class="fit f${esc(r["Fit (1-5)"])}">${esc(r["Fit (1-5)"] ?? "")}</span></td>
      <td class="company"><strong title="${esc(r.Company)}">${esc(r.Company)}</strong><small>${esc([r.City, r.Country].filter(Boolean).join(", "))}</small></td>
      <td>${productChips(r)}</td>
      <td class="email">${r["Primary email"] ? `${esc(r["Primary email"])} <button class="copy" data-copy="${esc(r["Primary email"])}" title="Copy email">⧉</button>` : `<span class="muted">no email</span>`}</td>
      <td>${statusPill(r)}${step(r) ? ` <span class="muted">${step(r)}/3</span>` : ""}</td>
      <td>${when(r).html}</td>
      <td>${done ? `<span class="pill green">✓ sent</span>` : rowActions(r)}</td>
    </tr>`;
  }).join("");
  const empty = $("#empty");
  empty.hidden = rows.length > 0;
  if (!rows.length) empty.innerHTML = emptyMessage();
  renderPager($("#pager"), {
    total: all.length, page, size,
    onGo: (n) => { state.page[state.view] = n; renderTable(); scrollToTable("#table-view"); },
    onSize: (n) => { state.pageSize = n; store.set("pageSize", n); state.page[state.view] = 1; renderTable(); },
  });
}

function emptyMessage() {
  const s = state.search;
  if (state.view === "today") {
    if (s?.running) return `<h3>Finding today's leads…</h3><p>${esc(s.progress?.phase || "")}. They appear here as soon as the search finishes.</p>`;
    const ready = state.rows.filter(viewOf("ready").test).length;
    return `<h3>No new leads yet today</h3><p>Searches run when you click Find leads.
      ${ready ? ` Meanwhile, <a href="#" data-goto="ready">${ready} earlier leads are ready to send</a>.` : ""}</p>
      <p><button class="btn gold" data-find>Find leads</button></p>`;
  }
  if (state.view === "followup") return `<h3>No follow-ups due</h3><p>Follow-ups come up 4 days after each email.</p>`;
  return `<h3>Nothing here</h3><p>Try clearing the search box or filters.</p>`;
}

function renderSearches({ refetch = true } = {}) {
  const s = state.search;
  const el = $("#searches-view");
  if (!s) { el.innerHTML = `<p class="muted">Loading…</p>`; return; }
  const detailsOpen = !!el.querySelector("details[open]");
  const r = s.last_result;
  const nxt = s.next_search || {};
  const ef = state.emailFinder;
  const rejected = r ? Object.entries(r.rejected || {}).map(([k, n]) => `<li>${n} × ${esc(k)}</li>`).join("") : "";
  el.innerHTML = `
    <div class="cards">
      <div class="card"><h3>Find leads</h3>
        ${s.running ? `<p><strong>Running now:</strong> ${esc(s.progress?.phase || "")}</p>` : ""}
        ${nxt.error ? `<p class="note warn">${esc(nxt.error)}</p>` : nxt.cluster ? `<p>Next product group: ${esc(nxt.cluster.name)}</p>` : ""}
        <p class="muted">Up to ${s.daily_target} leads with a published email per search: first emails for companies already on file, then new companies, found by the crawler (public directories) or by your Claude. There is no schedule: a search runs when you click.</p>
        <p><button class="btn gold" data-find ${s.running ? "disabled" : ""}>Find leads</button></p>
      </div>
      <div class="card"><h3>Last search</h3>
        ${s.last_error ? `<p class="note warn">Failed ${esc(fmtWhen(s.last_error.when))}: ${esc(s.last_error.message)}</p>` : ""}
        ${r ? `<p><strong>${leadsFound(r)} leads ready to email</strong> ${esc(fmtWhen(r.finished))}</p>
          ${r.emails_tried ? `<p>${r.emails_found || 0} emails found for companies on file (${r.emails_tried} checked)</p>` : ""}
          ${r.cluster ? `<p>${r.added} new companies · ${esc(r.cluster.name)} · ${esc(r.markets.join(", "))}</p>
          <p class="muted">${r.candidates} companies found → ${r.qualified} qualified → ${r.added} added${r.parked ? ` (${r.parked} waiting: Excel had the file open)` : ""}</p>` :
          `<p class="muted">No new-company search needed: the day's target was met.</p>`}
          ${rejected ? `<details${detailsOpen ? " open" : ""}><summary class="muted">Why others were left out</summary><ul>${rejected}</ul></details>` : ""}` : `<p class="muted">No search yet.</p>`}
      </div>
      ${ef ? `<div class="card"><h3>Companies without an email</h3>
        <p><strong>${ef.missing}</strong> companies on file still need an email. They are hidden from these lists until one is found.</p>
        <p class="muted">${ef.waiting} due for a try in the next search${ef.gave_up ? ` · ${ef.gave_up} given up after ${ef.max_tries} tries` : ""}${ef.found_total ? ` · ${ef.found_total} found so far` : ""}</p>
        <p class="muted">Hunter backup: ${ef.hunter.enabled ? `${ef.hunter.used} of ${ef.hunter.cap} free searches used this month` : "off"}</p>
      </div>` : ""}
      <div class="card"><h3>Product groups</h3>
        <ul class="groups">${(s.clusters || []).map((c) => `<li><span class="state pill ${c.enabled ? "green" : ""}">${c.enabled ? "On" : "Off"}</span>
          <div>${esc(c.name)}${c.enabled ? "" : `<small>Waiting for: ${esc(c.waiting_for)}</small>`}</div></li>`).join("")}</ul>
      </div>
    </div>
    <div class="table-wrap"><table class="plain">
      <thead><tr><th>Date</th><th>Product group</th><th>Markets</th><th>New companies</th><th>Emails found</th><th>Priority A / B / C</th><th>Named emails</th><th>Left out</th></tr></thead>
      <tbody id="history-body"><tr><td colspan="8" class="muted">Loading…</td></tr></tbody></table>
      <nav class="pager" id="history-pager" hidden aria-label="Search history pages"></nav></div>`;
  const names = Object.fromEntries((s.clusters || []).map((c) => [c.id, c.name]));
  if (!refetch && state.historyRuns.length) return renderHistory(names);
  api("/api/search/history").then(({ runs }) => {
    if (state.view !== "searches") return;
    state.historyRuns = runs;
    renderHistory(names);
  }).catch((e) => toast(e.message, { error: true }));
}

function renderHistory(names) {
  const runs = state.historyRuns;
  const size = 10;
  const page = (state.historyPage = clampPage(state.historyPage, runs.length, size));
  const dash = (v) => (v === undefined || v === null || v === "" ? "—" : esc(v));
  $("#history-body").innerHTML = runs.slice((page - 1) * size, page * size).map((h) => `<tr><td class="nowrap">${fmtDate(h.date)}</td>
    <td>${h.cluster ? esc(names[h.cluster] || h.cluster) : `<span class="muted">Emails for companies on file</span>`}</td>
    <td>${esc((h.markets || "").split(";").filter(Boolean).join(", ")) || "—"}</td><td><strong>${dash(h.leads)}</strong></td><td>${dash(h.emails_found)}</td>
    <td>${h.cluster ? `${dash(h.A)} / ${dash(h.B)} / ${dash(h.C)}` : "—"}</td><td>${dash(h.named_email)}</td><td class="muted">${dash(h.rejected)}</td></tr>`).join("")
    || `<tr><td colspan="8" class="muted">No searches yet.</td></tr>`;
  renderPager($("#history-pager"), { total: runs.length, page, size, noun: "searches",
    onGo: (n) => { state.historyPage = n; renderHistory(names); } });
}

async function renderActivity(scroll = false) {
  try {
    const size = state.pageSize;
    const data = await api(`/api/activity?page=${state.activityPage}&size=${size}`);
    if (state.view !== "activity") return;
    const last = Math.max(1, Math.ceil(data.total / size));
    if (state.activityPage > last) { state.activityPage = last; return renderActivity(scroll); }
    $("#activity-body").innerHTML = data.activity.map((a) => `<tr><td class="muted nowrap">${esc(a.time)}</td><td>${esc(a.id)}</td><td>${esc(a.company)}</td>
      <td>${esc(a.action)}</td><td class="muted">${esc(a.details)}</td></tr>`).join("") || `<tr><td colspan="5" class="muted">No activity yet.</td></tr>`;
    renderPager($("#activity-pager"), {
      total: data.total, page: state.activityPage, size, noun: "entries",
      onGo: (n) => { state.activityPage = n; renderActivity(true); },
      onSize: (n) => { state.pageSize = n; store.set("pageSize", n); state.activityPage = 1; renderActivity(); },
    });
    if (scroll) scrollToTable("#activity-view");
  } catch (e) { toast(e.message, { error: true }); }
}

function render() {
  renderKpis();
  renderTabs();
  const special = viewOf(state.view).special;
  $("#table-view").hidden = !!special;
  $("#filters").hidden = !!special;
  $("#searches-view").hidden = state.view !== "searches";
  $("#activity-view").hidden = state.view !== "activity";
  $("#f-status").hidden = state.view !== "all";
  $("#pager").hidden = !!special;
  if (state.view === "searches") renderSearches();
  else if (state.view === "activity") renderActivity();
  else renderTable();
}

/* ------------------------------------------------------------------ actions */
const leadById = (id) => state.rows.find((r) => r.ID === id);

function replaceLead(updated) {
  const i = state.rows.findIndex((r) => r.ID === updated.ID);
  if (i >= 0) state.rows[i] = updated;
  render();
  if (state.selected === updated.ID) openDrawer(updated);
}

const busy = new Set();     // lead IDs with a request in flight

/** Disables every button for this lead while a request runs. */
function setBusy(id, on) {
  if (on) busy.add(id); else busy.delete(id);
  document.querySelectorAll("[data-sent], [data-compose], #drawer [data-act], #c-mark").forEach((b) => {
    const forLead = b.dataset.sent || b.dataset.compose || (b.closest("#drawer") ? state.selected : state.composing);
    if (forLead !== id) return;
    if (on) { b.dataset.wasDisabled = b.disabled ? "1" : ""; b.disabled = true; }
    else if ("wasDisabled" in b.dataset) { b.disabled = b.dataset.wasDisabled === "1"; delete b.dataset.wasDisabled; }
  });
}

async function runAction(lead, action, extra = {}) {
  if (!lead?.ID || busy.has(lead.ID)) return null;
  if (action === "reset" && !confirm(`Clear all send tracking for ${lead.Company}?`)) return null;
  setBusy(lead.ID, true);
  try {
    const { lead: updated } = await api("/api/action", { id: lead.ID, action, ...extra });
    busy.delete(lead.ID);
    replaceLead(updated);
    return updated;
  } catch (e) {
    toast(e.message, { error: true });
    return null;
  } finally {
    setBusy(lead.ID, false);
  }
}

async function markSent(lead, extra = {}) {
  const firstSend = step(lead) === 0;
  const updated = await runAction(lead, "sent", { owner: state.sender, ...extra });
  if (!updated) return null;
  toast(`${lead.Company}: ${updated["Send status"]}`, firstSend ? { action: { label: "Undo", fn: () => undoFirstSend(updated) } } : {});
  return updated;
}

async function undoFirstSend(lead) {
  try {
    const { lead: updated } = await api("/api/action", { id: lead.ID, action: "reset" });
    replaceLead(updated);
    toast("Undone: back to not sent");
  } catch (e) { toast(e.message, { error: true }); }
}

async function saveFields(lead, fields) {
  const changes = {};
  for (const [k, v] of Object.entries(fields)) if ((lead[k] ?? "") !== v) changes[k] = v;
  if (!Object.keys(changes).length) return toast("Nothing changed");
  try {
    const { lead: updated } = await api("/api/update", { id: lead.ID, changes, label: "Edited " + Object.keys(changes).join(", ") });
    state.drawerDirty = false;
    replaceLead(updated);
    toast("Saved to Excel");
  } catch (e) { toast(e.message, { error: true }); }
}

/* ------------------------------------------------------------------ drawer */
function openDrawer(lead) {
  state.selected = lead.ID;
  state.drawerDirty = false;
  const c = canSend(lead);
  const s = step(lead);
  const links = [lead.Website, lead["Product link 1"], lead["Product link 2"], lead.LinkedIn].map(safeUrl).filter(Boolean);
  const opt = (list, val) => list.map((v) => `<option ${v === (val || "") ? "selected" : ""} value="${esc(v)}">${esc(v || "—")}</option>`).join("");
  $("#drawer-inner").innerHTML = `
    <button class="btn ghost icon close" id="d-close" aria-label="Close">✕</button>
    <h2>${esc(lead.Company)}</h2>
    <div class="sub">${esc(lead.ID)} · ${esc([lead.City, lead.Country].filter(Boolean).join(", "))} · ${esc(lead["Buyer type"] || "")} · fit ${esc(lead["Fit (1-5)"])}/5</div>
    <div style="margin-top:10px;display:flex;gap:8px;align-items:center;flex-wrap:wrap">${statusPill(lead)} <span class="muted">Email ${s}/3</span>
      ${lead["Last sent"] ? `<span class="muted">· last sent ${fmtDate(lead["Last sent"])}</span>` : ""}
      ${lead["Next follow-up"] ? `<span class="${lead["Next follow-up"] <= state.today ? "due" : "muted"}">· follow-up ${fmtDate(lead["Next follow-up"])}</span>` : ""}</div>

    <section>
      <h3>Target products</h3>
      ${productChips(lead, 8)}
      ${lead["Pitch notes"] ? `<p class="note">${esc(lead["Pitch notes"])}</p>` : ""}
      <div class="links">${links.map((l) => `<a href="${esc(l)}" target="_blank" rel="noopener">${esc(l)}</a>`).join("")}</div>
    </section>

    <section>
      <h3>Email</h3>
      ${c.ok ? "" : `<p class="note warn">${esc(c.why)}</p>`}
      <div class="actions">
        <button class="btn primary" id="d-compose" ${c.ok ? "" : "disabled"}>✉ ${s === 0 ? "Compose first email" : `Compose follow-up ${s}`}</button>
        <button class="btn" data-act="sent" ${c.ok ? "" : "disabled"}>✓ Mark sent</button>
      </div>
      <div class="actions" style="margin-top:8px">
        <button class="btn small" data-act="replied-interested">Replied: interested</button>
        <button class="btn small" data-act="replied-not-now">Not now</button>
        <button class="btn small" data-act="replied-not-interested">Not interested</button>
        <button class="btn small warn" data-act="bounced">Bounced</button>
        <button class="btn small warn" data-act="unsubscribed">Unsubscribed</button>
        <button class="btn small ghost" data-act="reset" title="Clear send tracking">Reset</button>
      </div>
    </section>

    <section>
      <h3>Contact</h3>
      <dl class="kv">
        <dt>Email</dt><dd>${lead["Primary email"] ? `<span class="email">${esc(lead["Primary email"])}</span> <button class="copy" data-copy="${esc(lead["Primary email"])}">⧉</button>
          <div class="muted" style="font-size:12px">${esc(lead["Email type"] || "")}${lead["Mail server check"] ? ` · mail server ${esc(lead["Mail server check"])}` : ""}</div>` : "—"}</dd>
        <dt>Other emails</dt><dd>${esc(lead["Other emails found"] || "—")}</dd>
        <dt>Found on</dt><dd>${safeUrl(lead["Email found on"]) && /^https?:/i.test(lead["Email found on"]) ? `<a href="${esc(safeUrl(lead["Email found on"]))}" target="_blank" rel="noopener">${esc(lead["Email found on"])}</a>` : esc(lead["Email found on"] || "—")}</dd>
        <dt>Phone</dt><dd>${esc(lead.Phone || "—")}</dd>
        <dt>Country rule</dt><dd>${esc(lead["OK to cold email"] || "")} · ${esc(lead["Email rule (country)"] || "")}</dd>
      </dl>
    </section>

    ${(lead._contacts || []).length ? `<section><h3>Buyer contacts (agent)</h3>${lead._contacts.map((x) => `
      <div class="note"><strong>${esc(x.Name || "—")}</strong> · ${esc(x.Title || "")} <span class="pill">${esc(x.Role || "")}</span><br>
      <span class="email">${esc(x.Email)}</span> <span class="muted">(${esc(x.Verification || "")})</span>
      ${x.Email !== lead["Primary email"] ? `<div style="margin-top:6px"><button class="btn small" data-use-email="${esc(x.Email)}">Use as primary email</button></div>` : ""}</div>`).join("")}</section>` : ""}

    <section>
      <h3>Deal</h3>
      <label>Outcome <select id="d-outcome">${opt(state.options.outcome || [], lead.Outcome)}</select></label>
      <label>Owner <select id="d-owner">${opt(state.options.owner || [], lead.Owner)}</select></label>
      <label>Primary email <input id="d-email" type="email" value="${esc(lead["Primary email"] || "")}" /></label>
      <label>Notes <textarea id="d-notes" rows="4">${esc(lead.Notes || "")}</textarea></label>
      <button class="btn primary" id="d-save">Save changes</button>
    </section>

    <section>
      <h3>About</h3>
      <dl class="kv">
        <dt>Product group</dt><dd>${esc(lead.Segment || "")}</dd>
        <dt>Industry</dt><dd>${esc(lead.Industry || "")}</dd>
        <dt>Employees</dt><dd>${esc(lead.Employees || "—")}</dd>
        <dt>Added</dt><dd>${lead["Added on"] ? `${fmtDate(lead["Added on"])} · ${esc(lead["Lead source"] || "")}` : "—"}</dd>
        <dt>First sent</dt><dd>${fmtDate(lead["First sent"]) || "—"}</dd>
      </dl>
      <p class="muted" style="font-size:13px">${esc(lead["Company description"] || "")}</p>
    </section>`;
  $("#drawer").classList.add("open");
  $("#drawer").setAttribute("aria-hidden", "false");
  $("#scrim").hidden = false;
  $$("#leads tbody tr").forEach((tr) => tr.classList.toggle("selected", tr.dataset.id === lead.ID));

  ["#d-outcome", "#d-owner", "#d-email", "#d-notes"].forEach((s) => $(s).addEventListener("input", () => (state.drawerDirty = true)));
  $("#d-close").onclick = closeDrawer;
  $("#d-compose").onclick = () => openCompose(lead);
  $$("#drawer [data-act]").forEach((b) => (b.onclick = () => (b.dataset.act === "sent" ? markSent(lead) : runAction(lead, b.dataset.act))));
  $$("#drawer [data-use-email]").forEach((b) => (b.onclick = () => saveFields(lead, { "Primary email": b.dataset.useEmail })));
  $("#d-save").onclick = () => saveFields(lead, { Outcome: $("#d-outcome").value, Owner: $("#d-owner").value,
    "Primary email": $("#d-email").value.trim(), Notes: $("#d-notes").value.trim() });
}

function closeDrawer() {
  if (state.drawerDirty && !confirm("Discard unsaved changes?")) return;
  state.selected = null;
  state.drawerDirty = false;
  $("#drawer").classList.remove("open");
  $("#drawer").setAttribute("aria-hidden", "true");
  $("#scrim").hidden = true;
  $$("#leads tbody tr.selected").forEach((tr) => tr.classList.remove("selected"));
}

/* ------------------------------------------------------------------ compose */
/** The named contact, only when the email address is that person's own (from "Contact: Jane Doe, Buyer." in Notes). */
function contactName(lead) {
  if (lead["Email type"] !== "Named person") return "";
  const m = String(lead.Notes || "").match(/Contact:\s*([^,.;]{3,60})/);
  return m ? m[1].trim() : "";
}

const longDate = (iso) => (iso ? new Date(String(iso).slice(0, 10) + "T00:00:00").toLocaleDateString("en-GB", { day: "numeric", month: "long" }) : "");

/** The lead's recommended products (up to 3), each with what the workbook's Products tab records about it. */
function leadProducts(lead) {
  const names = (lead["Recommended products"] || "").split(",").map((s) => s.trim()).filter(Boolean).slice(0, 3);
  return names.map((name, i) => {
    const p = state.products[name] || {};
    const link = safeUrl(p["Email link (tracked)"]) || safeUrl(lead[`Product link ${i + 1}`]);
    return { name, cas: p["CAS number"], grade: p["Typical grade"], form: p["Physical form"], uses: p.Applications, link };
  });
}
const joinAnd = (list, and = "and") => (list.length > 1 ? `${list.slice(0, -1).join(", ")} ${and} ${list.at(-1)}` : list[0] || "");

/** Which of the lead's products its own website shows it works with: the ones named (or whose CAS number is given)
 *  in the research evidence, i.e. Demand_Evidence on a product-level lead, or "Evidence: site mentions ..." in Notes.
 *  A recommended product the research only inferred (category match, default pick) is not "seen". */
function seenOnSite(lead, items) {
  const evidence = [
    String(lead["Evidence level"] || "").toLowerCase() === "product" ? lead.Demand_Evidence : "",
    (String(lead.Notes || "").match(/Evidence: site mentions (.*?)\.(?:\s|$)/) || [])[1],
  ].filter(Boolean).join(" ").toLowerCase();
  if (!evidence) return [];
  return items.filter((p) => evidence.includes(p.name.toLowerCase()) || (p.cas && evidence.includes(String(p.cas).toLowerCase())));
}

/** Plain-text emails. The first is a product-supply email, not a general introduction: "your website shows you work
 *  with these products; we supply them and can supply them to you", then the product block (only facts from the
 *  Products tab), what we provide, and a request for the buyer's requirements. It says "you work with" only for
 *  products the research saw on the company's own site; other recommended products are offered as relevant.
 *  Company claims stay within what Sheetal may claim (supplier and export partner since 2005; no manufacturing or
 *  certifications). No closing or signature: the sender's mail app adds the company signature. */
function template(lead, stepNo) {
  const company = lead.Company;
  const all = leadProducts(lead);
  const seen = seenOnSite(lead, all);
  const others = all.filter((p) => !seen.includes(p));
  const items = [...seen, ...others];                      // the products they work with come first everywhere
  const names = (list) => joinAnd(list.map((p) => p.name));
  const withCas = (list) => joinAnd(list.map((p) => (p.cas ? `${p.name} (CAS ${p.cas})` : p.name)));
  const them = (list) => (list.length > 1 ? "them" : "it");
  const products = items.length ? names(items) : "our products";
  const plural = items.length > 1;
  const owner = /s$/i.test(company) ? `${company}'` : `${company}'s`;
  const greeting = `Dear ${contactName(lead) || "Procurement & Sourcing Team"},`;
  // EU/UK (GDPR, PECR): say where the address came from.
  const source = EUROPE.includes(lead.Region) ? " We found your contact details on your company website." : "";
  const about = "A little about us: established in 2005 and based in Ahmedabad, Gujarat, India, Sheetal Aromatics is a supplier and export partner for aromatic chemicals, specialty chemicals, pharmaceutical intermediates, essential oils, and food and pharma ingredients. We focus on reliable sourcing, consistent quality and competitive pricing.";
  const subjectNames = items.slice(0, 3).map((p) => p.name);
  const subject = items.length
    ? `Supply of ${items.length === 1 && items[0].cas ? `${items[0].name} (CAS ${items[0].cas})` : joinAnd(subjectNames, "&")} to ${company} | Sheetal Aromatics, India`
    : `Raw material supply to ${company} | Sheetal Aromatics, India`;
  // "You work with X; we supply X." Only the products seen on their site are stated as theirs.
  const why = (seen.length
    ? `While going through ${owner} website, we noticed that you work with ${withCas(seen)}. We supply ${seen.length > 1 ? "these products" : "this product"} and would be glad to supply ${them(seen)} to ${company}.`
      + (others.length ? ` We can also supply ${names(others)}, which may be useful to you as well.` : "")
    : items.length
      ? `Looking at ${owner} products, we believe ${withCas(items)} ${plural ? "are" : "is"} used in your line of work. We supply ${plural ? "these products" : "this product"} and would be glad to supply ${them(items)} to ${company}.`
      : `Looking at ${owner} products, we believe our aromatic chemicals and pharma raw materials could be useful to you, and we would be glad to supply them to ${company}.`) + source;

  if (consentOnly(lead)) {
    return {
      subject,
      body: `${greeting}\n\nGreetings from Sheetal Aromatics, India.\n\n${why}\n\n${about}\n\nMay we email you the specifications, prices and the COA and SDS for ${items.length > 1 ? "these products" : items.length ? "this product" : "our products"}? A one-word reply ("yes") is enough. If we don't hear back, we won't write again.\n\n`,
    };
  }
  if (stepNo === 1) {
    const block = (p) => [`Product: ${p.name}`, p.cas && `CAS Number: ${p.cas}`, p.grade && `Typical Grade: ${p.grade}`,
      p.form && `Available Forms: ${p.form}`, p.uses && `Applications: ${p.uses}`, p.link && `Product Details: ${p.link}`]
      .filter(Boolean).join("\n");
    const offering = items.length
      ? `${plural ? "Products" : "Product"} We Can Supply to ${company}\n\n${items.map(block).join("\n\n")}\n\n`
      : "";
    const support = "With Every Supply\n\n"
      + "- Competitive FOB and CIF quotations, to your specification\n"
      + "- Product specification and the latest COA\n"
      + "- Technical Data Sheet (TDS) and Safety Data Sheet (SDS)\n"
      + "- Packing as per your requirement\n"
      + "- Samples for quality evaluation before you order";
    const ask = "Your Requirement\n\n"
      + `If you are currently buying ${items.length ? (plural ? "any of these" : "this product") : "these materials"}, please share your requirement: grade or purity, form, estimated quantity, packing and destination port. We will send you a quotation along with the COA and SDS.\n\n`
      + "If purchasing is handled by a colleague, we would be grateful if you could forward this email to them or point us to the right person.";
    const optOut = "If you would prefer not to receive further emails from us, please reply and let us know.";
    return {
      subject,
      body: `${greeting}\n\nGreetings from Sheetal Aromatics, India!\n\n${why}\n\n${offering}${support}\n\n${ask}\n\n${about}\n\n${optOut}\n\n`,
    };
  }
  const sentOn = longDate(lead["Last sent"]);
  if (stepNo === 2) {
    return {
      subject: `Re: ${subject}`,
      body: `${greeting}\n\nFollowing up on our email${sentOn ? ` of ${sentOn}` : ""} about supplying ${products} to ${company}. We can quote ${plural ? "them" : "it"} to your specification, with the COA and SDS shared in advance, and send a sample first if you would like to test the material.\n\nIf purchasing is handled by a colleague, could you point us to the right person?\n\n`,
    };
  }
  return {
    subject: `Re: ${subject}`,
    body: `${greeting}\n\nThis is our last note on this. If ${products} ${plural ? "come" : "comes"} up in your sourcing plans, simply reply and we will send a quotation with the COA and SDS.\n\nThank you for your time.\n\n`,
  };
}

function openCompose(lead) {
  state.composing = lead.ID;
  const stepNo = Math.min(step(lead) + 1, 3);
  $("#c-to").value = lead["Primary email"] || "";
  $("#c-sender").value = state.sender;
  $("#c-step").value = String(stepNo);
  $("#compose-title").textContent = `Email to ${lead.Company}`;
  const warn = [];
  if (lead["OK to cold email"] === "Check") warn.push("Check the country email rule before sending.");
  if (String(lead["Email type"] || "").startsWith("Free-mail")) warn.push("Free-mail address: confirm it belongs to the company.");
  if (lead["Mail server check"] && !MAIL_SERVER_OK.includes(lead["Mail server check"])) warn.push(`Mail server check: ${lead["Mail server check"]}.`);
  $("#c-warning").textContent = warn.join(" ");
  const fill = () => {
    const t = template(lead, Number($("#c-step").value));
    $("#c-subject").value = t.subject;
    $("#c-body").value = t.body;
  };
  fill();
  $("#c-step").onchange = fill;
  $("#c-sender").onchange = fill;
  $("#c-copy").onclick = () => copyText(`Subject: ${$("#c-subject").value}\n\n${$("#c-body").value}`, "Email copied: paste it into your mail app");
  $("#c-open").onclick = async () => {
    const to = encodeURIComponent($("#c-to").value.trim()), subject = encodeURIComponent($("#c-subject").value);
    const full = `mailto:${to}?subject=${subject}&body=${encodeURIComponent($("#c-body").value)}`;
    if (full.length <= MAILTO_LIMIT) { window.location.href = full; return; }
    // Too long for a mailto link (the end, with the unsubscribe line, would be cut): copy the text instead.
    try {
      await navigator.clipboard.writeText($("#c-body").value);
      toast("The message is long, so it was copied: paste it into the email that opens", { ms: 6000 });
    } catch { toast("Message too long for a mail link: use Copy text instead", { error: true }); return; }
    window.location.href = `mailto:${to}?subject=${subject}`;
  };
  $("#c-mark").disabled = busy.has(lead.ID);
  $("#c-mark").onclick = async () => {
    const updated = await markSent(lead, { owner: $("#c-sender").value, subject: $("#c-subject").value });
    if (updated) $("#compose").close();
  };
  $("#compose").showModal();
}

/* ------------------------------------------------------------------ agent sync (optional) */
function wireAgentButtons() {
  $("#agent-push").onclick = async () => {
    try { const r = await api("/api/agent/push", {}); toast(`Sent ${r.sent} companies to the agent (${r.written} saved there).`); }
    catch (e) { toast(e.message, { error: true }); }
  };
  $("#agent-pull").onclick = async () => {
    try { const r = await api("/api/agent/pull", {}); toast(`${r.contacts} contacts pulled · ${r.primaryFilled} emails filled`); await load(); }
    catch (e) { toast(e.message, { error: true }); }
  };
}

/* ------------------------------------------------------------------ events */
document.addEventListener("click", (e) => {
  const t = e.target;
  const kpiOrTab = t.closest("[data-view]");
  if (kpiOrTab && (kpiOrTab.classList.contains("tab") || kpiOrTab.classList.contains("kpi"))) return setView(kpiOrTab.dataset.view);
  if (t.closest("[data-find]")) return findNow();
  const go = t.closest("[data-goto]");
  if (go) { e.preventDefault(); return setView(go.dataset.goto); }
  const cp = t.closest("[data-copy]");
  if (cp) { e.stopPropagation(); return copyText(cp.dataset.copy, "Email copied"); }
  const compose = t.closest("[data-compose]");
  if (compose) { e.stopPropagation(); const lead = leadById(compose.dataset.compose); return lead && openCompose(lead); }
  const sent = t.closest("[data-sent]");
  if (sent) { e.stopPropagation(); const lead = leadById(sent.dataset.sent); return lead && markSent(lead); }
  const th = t.closest("#leads th[data-sort]");
  if (th) {
    const [key, dir] = state.sort[state.view] || viewOf(state.view).sort;
    state.sort[state.view] = [th.dataset.sort, key === th.dataset.sort && dir === "desc" ? "asc" : "desc"];
    state.page[state.view] = 1;
    return renderTable();
  }
  const tr = t.closest("#leads tbody tr[data-id]");
  if (tr && tr.dataset.id) { const lead = leadById(tr.dataset.id); if (lead) openDrawer(lead); }
});

["#f-search", "#f-country", "#f-group", "#f-fit", "#f-status"].forEach((s) => $(s).addEventListener("input", () => {
  state.page[state.view] = 1;
  renderTable();
}));
$("#scrim").addEventListener("click", closeDrawer);
// Enter in a compose field would submit the dialog's form and close it, losing edits. Only the ✕ closes it.
$("#compose form").addEventListener("submit", (e) => { if (e.submitter?.value !== "cancel") e.preventDefault(); });
$("#refresh").addEventListener("click", () => load().then(() => toast(state.cloud ? "Reloaded" : "Reloaded from Excel")));
$("#upload-file").addEventListener("change", (e) => uploadWorkbook(e.target.files[0]));
$("#find-now").addEventListener("click", findNow);
$("#s-copy").addEventListener("click", copyPromptAndOpenClaude);
$("#s-crawler").addEventListener("click", () => startSearch("crawler"));
$("#s-claude").addEventListener("click", () => startSearch("claude"));
$("#find form").addEventListener("submit", (e) => { if (e.submitter?.value !== "cancel") e.preventDefault(); });
$("#sender").value = state.sender;
$("#sender").addEventListener("change", (e) => { state.sender = e.target.value; store.set("sender", state.sender); });
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && $("#drawer").classList.contains("open") && !$("#compose").open) closeDrawer();
  if (e.key === "/" && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) { e.preventDefault(); $("#f-search").focus(); }
});
// Pick up edits made in Excel when you come back to this tab.
document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") { load(); loadSearch(); } });

if (viewOf(location.hash.slice(1))) state.view = location.hash.slice(1);
load({ keepDrawer: false });
loadSearch();
