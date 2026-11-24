/* Outreach dashboard: reads and writes data/outreach-master.xlsx through server.py. */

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

const state = {
  rows: [],
  options: {},
  today: new Date().toISOString().slice(0, 10),
  view: "ready",
  sort: { key: "Fit (1-5)", dir: "desc" },
  selected: null,
  activity: [],
};

const VIEWS = [
  { id: "ready", label: "Ready to email", test: (r) => String(r["Next action"] || "").startsWith("Ready to email") && (r["Send status"] || "Not sent") === "Not sent" },
  { id: "followup", label: "Follow-ups due", test: (r) => r["Next follow-up"] && r["Next follow-up"] <= state.today },
  { id: "inprogress", label: "In sequence", test: (r) => String(r["Send status"] || "").startsWith("Sent") || r["Send status"] === "Queued" },
  { id: "replied", label: "Replies", test: (r) => String(r["Send status"] || "").startsWith("Replied") },
  { id: "research", label: "Needs research", test: (r) => !r["Primary email"] && r["OK to cold email"] !== "No" },
  { id: "linkedin", label: "LinkedIn / phone", test: (r) => r["OK to cold email"] === "No" },
  { id: "all", label: "All leads", test: () => true },
  { id: "activity", label: "Activity log", test: () => false },
];

/* ------------------------------------------------------------------ helpers */
const $ = (s) => document.querySelector(s);
const esc = (v) =>
  String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
const fmtDate = (iso) => (iso ? new Date(iso + "T00:00:00").toLocaleDateString("en-GB", { day: "2-digit", month: "short", year: "numeric" }) : "");

function toast(msg, isError = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast show" + (isError ? " error" : "");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (t.className = "toast"), isError ? 6000 : 2600);
}

async function api(path, body) {
  const res = await fetch(path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {});
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function statusPill(s) {
  s = s || "Not sent";
  let cls = "";
  if (s === "Replied - interested") cls = "green";
  else if (s.startsWith("Sent") || s === "Queued") cls = "blue";
  else if (s === "Replied - not now") cls = "amber";
  else if (["Bounced", "Unsubscribed"].includes(s)) cls = "red";
  return `<span class="pill ${cls}">${esc(s)}</span>`;
}

/* -------------------------------------------------------------------- load */
async function load(keepSelection = true) {
  try {
    const data = await api("/api/data");
    state.rows = data.rows;
    state.options = data.options;
    state.today = data.today;
    $("#file-modified").textContent = `Excel last saved ${data.modified}`;
    $("#agent-push").hidden = !data.agent;
    $("#agent-pull").hidden = !data.agent;
    buildFilters();
    render();
    if (keepSelection && state.selected) {
      const lead = state.rows.find((r) => r.ID === state.selected);
      if (lead) openDrawer(lead);
    }
  } catch (e) {
    toast(e.message, true);
  }
}

async function loadActivity() {
  try {
    state.activity = (await api("/api/activity")).activity;
    $("#activity-body").innerHTML =
      state.activity
        .map((a) => `<tr><td class="muted">${esc(a.time)}</td><td>${esc(a.id)}</td><td>${esc(a.company)}</td><td>${esc(a.action)}</td><td class="muted">${esc(a.details)}</td></tr>`)
        .join("") || `<tr><td colspan="5" class="muted">No activity yet. Actions you take in the dashboard are logged here and in the "Activity" sheet.</td></tr>`;
  } catch (e) {
    toast(e.message, true);
  }
}

/* ----------------------------------------------------------------- filters */
function fillSelect(el, values, allLabel, keep) {
  const current = keep ? el.value : "";
  el.innerHTML = `<option value="">${allLabel}</option>` + values.map((v) => `<option>${esc(v)}</option>`).join("");
  if (current && values.includes(current)) el.value = current;
}

function buildFilters() {
  const countries = [...new Set(state.rows.map((r) => r.Country).filter(Boolean))].sort();
  fillSelect($("#f-country"), countries, "All countries", true);
  fillSelect($("#f-status"), state.options.status || [], "Any status", true);
  fillSelect($("#f-owner"), (state.options.owner || []).filter(Boolean), "Any owner", true);
}

function filtered() {
  const view = VIEWS.find((v) => v.id === state.view);
  const q = $("#f-search").value.trim().toLowerCase();
  const country = $("#f-country").value;
  const status = $("#f-status").value;
  const fit = Number($("#f-fit").value || 0);
  const owner = $("#f-owner").value;
  let rows = state.rows.filter(view.test);
  if (q) rows = rows.filter((r) => ["ID", "Company", "Primary email", "Country", "City", "Recommended products", "Notes", "Industry", "Buyer type"].some((k) => String(r[k] || "").toLowerCase().includes(q)));
  if (country) rows = rows.filter((r) => r.Country === country);
  if (status) rows = rows.filter((r) => (r["Send status"] || "Not sent") === status);
  if (fit) rows = rows.filter((r) => Number(r["Fit (1-5)"] || 0) >= fit);
  if (owner) rows = rows.filter((r) => r.Owner === owner);
  const { key, dir } = state.sort;
  rows.sort((a, b) => {
    const x = a[key] ?? "", y = b[key] ?? "";
    const c = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y), undefined, { numeric: true });
    return dir === "asc" ? c : -c;
  });
  return rows;
}

/* ------------------------------------------------------------------ render */
function renderKpis() {
  const r = state.rows;
  const sentAny = r.filter((x) => /^(Sent|Replied)|Bounced|Unsubscribed/.test(x["Send status"] || "")).length;
  const replied = r.filter((x) => String(x["Send status"] || "").startsWith("Replied")).length;
  const interested = r.filter((x) => x["Send status"] === "Replied - interested").length;
  const bounced = r.filter((x) => x["Send status"] === "Bounced").length;
  const due = r.filter((x) => x["Next follow-up"] && x["Next follow-up"] <= state.today).length;
  const pct = (n) => (sentAny ? `${((n / sentAny) * 100).toFixed(1)}%` : "–");
  const kpis = [
    ["Leads", r.length],
    ["With email", r.filter((x) => x["Primary email"]).length],
    ["Ready to email", r.filter(VIEWS[0].test).length],
    ["Emailed", sentAny],
    ["Follow-ups due", due, due ? "alert" : ""],
    ["Replies", `${replied} · ${pct(replied)}`],
    ["Interested", interested],
    ["Bounce rate", pct(bounced), sentAny && bounced / sentAny > 0.02 ? "bad" : ""],
  ];
  $("#kpis").innerHTML = kpis.map(([l, v, cls]) => `<div class="kpi ${cls || ""}"><div class="v">${esc(v)}</div><div class="l">${esc(l)}</div></div>`).join("");
}

function renderTabs() {
  $("#tabs").innerHTML = VIEWS.map((v) => {
    const n = v.id === "activity" ? "" : `<span class="badge">${state.rows.filter(v.test).length}</span>`;
    return `<button class="tab" role="tab" data-view="${v.id}" aria-selected="${state.view === v.id}">${esc(v.label)}${n}</button>`;
  }).join("");
}

function renderTable() {
  const rows = filtered();
  $("#row-count").textContent = `${rows.length} shown`;
  document.querySelectorAll("#leads th").forEach((th) => {
    th.classList.toggle("sorted", th.dataset.sort === state.sort.key);
    th.classList.toggle("asc", th.dataset.sort === state.sort.key && state.sort.dir === "asc");
  });
  $("#leads tbody").innerHTML =
    rows
      .map((r) => {
        const due = r["Next follow-up"] && r["Next follow-up"] <= state.today;
        return `<tr data-id="${esc(r.ID)}" class="${state.selected === r.ID ? "selected" : ""}">
          <td class="muted">${esc(r.ID)}</td>
          <td class="company" title="${esc(r.Company)}">${esc(r.Company)}</td>
          <td>${esc(r.Country)}</td>
          <td><span class="fit f${esc(r["Fit (1-5)"])}">${esc(r["Fit (1-5)"])}</span></td>
          <td class="email">${esc(r["Primary email"] || "")}${r["Primary email"] ? "" : `<span class="muted">—</span>`}</td>
          <td>${statusPill(r["Send status"])}</td>
          <td>${esc(r["Sequence step"] ?? 0)}/3</td>
          <td class="muted">${fmtDate(r["Last sent"])}</td>
          <td class="${due ? "due" : "muted"}">${fmtDate(r["Next follow-up"])}${due ? " • due" : ""}</td>
          <td>${esc(r.Outcome || "")}</td>
          <td>${esc(r.Owner || "")}</td>
        </tr>`;
      })
      .join("") || `<tr><td colspan="11" class="muted" style="padding:24px">Nothing here with the current filters.</td></tr>`;
}

function render() {
  renderKpis();
  renderTabs();
  const activity = state.view === "activity";
  $("#table-view").hidden = activity;
  $("#activity-view").hidden = !activity;
  $("#filters").hidden = activity;
  if (activity) loadActivity();
  else renderTable();
}

/* ------------------------------------------------------------------ drawer */
function openDrawer(lead) {
  state.selected = lead.ID;
  const blocked = lead["OK to cold email"] === "No" || SUPPRESSED.includes(lead["Send status"]);
  const step = Number(lead["Sequence step"] || 0);
  const links = [lead["Website"], lead["LinkedIn"], lead["Product link 1"], lead["Product link 2"]].filter(Boolean);
  const opt = (list, val) => list.map((v) => `<option ${v === (val || "") ? "selected" : ""} value="${esc(v)}">${esc(v || "—")}</option>`).join("");
  $("#drawer-inner").innerHTML = `
    <button class="btn ghost small close" id="d-close" aria-label="Close">✕</button>
    <h2>${esc(lead.Company)}</h2>
    <div class="sub">${esc(lead.ID)} · ${esc([lead.City, lead.Country].filter(Boolean).join(", "))} · ${esc(lead["Buyer type"])} · fit ${esc(lead["Fit (1-5)"])}/5</div>

    <section>
      <h3>Status</h3>
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
        ${statusPill(lead["Send status"])}
        <span class="muted">Step ${step}/3</span>
        ${lead["Last sent"] ? `<span class="muted">· last sent ${fmtDate(lead["Last sent"])}</span>` : ""}
        ${lead["Next follow-up"] ? `<span class="${lead["Next follow-up"] <= state.today ? "due" : "muted"}">· follow-up ${fmtDate(lead["Next follow-up"])}</span>` : ""}
      </div>
      <p class="note" style="margin-top:10px"><strong>Next action:</strong> ${esc(lead["Next action"])}</p>
      <div class="actions" style="margin-top:10px">
        <button class="btn primary" id="d-compose" ${!lead["Primary email"] || blocked ? "disabled" : ""}>✉ Compose ${step === 0 ? "first email" : step < 3 ? `follow-up ${step}` : "email"}</button>
        <button class="btn" data-action="sent" ${!lead["Primary email"] || blocked || step >= 3 ? "disabled" : ""}>✓ Mark sent</button>
        <button class="btn" data-action="queued">Queue</button>
      </div>
      <div class="actions" style="margin-top:8px">
        <button class="btn small" data-action="replied-interested">Replied: interested</button>
        <button class="btn small" data-action="replied-not-now">Replied: not now</button>
        <button class="btn small" data-action="replied-not-interested">Replied: not interested</button>
        <button class="btn small warn" data-action="bounced">Bounced</button>
        <button class="btn small warn" data-action="unsubscribed">Unsubscribed</button>
        <button class="btn small ghost" data-action="reset" title="Clear sequence tracking for this lead">Reset</button>
      </div>
    </section>

    <section>
      <h3>Deal</h3>
      <label>Outcome <select id="d-outcome">${opt(state.options.outcome || [], lead.Outcome)}</select></label>
      <label>Owner <select id="d-owner">${opt(state.options.owner || [], lead.Owner)}</select></label>
      <label>Primary email <input id="d-email" type="email" value="${esc(lead["Primary email"] || "")}" placeholder="Add an email you found" /></label>
      <label>Notes <textarea id="d-notes" rows="4" placeholder="Call notes, grades asked for, quantities, next step…">${esc(lead.Notes || "")}</textarea></label>
      <div class="actions" style="margin-top:10px"><button class="btn primary" id="d-save">Save changes</button></div>
    </section>

    <section>
      <h3>Contact</h3>
      <dl class="kv">
        <dt>Email</dt><dd>${lead["Primary email"] ? `<a href="mailto:${esc(lead["Primary email"])}">${esc(lead["Primary email"])}</a> <span class="muted">(${esc(lead["Email type"] || "")}, mail server: ${esc(lead["Mail server check"] || "–")})</span>` : "—"}</dd>
        <dt>Other emails</dt><dd>${esc(lead["Other emails found"] || "—")}</dd>
        <dt>Found on</dt><dd>${lead["Email found on"] ? `<a href="${esc(lead["Email found on"])}" target="_blank" rel="noopener">${esc(lead["Email found on"])}</a>` : "—"}</dd>
        <dt>Phone</dt><dd>${esc(lead.Phone || "—")}</dd>
        <dt>OK to cold email</dt><dd>${esc(lead["OK to cold email"])} · ${esc(lead.Channel || "")}</dd>
        <dt>Country rule</dt><dd>${esc(lead["Email rule (country)"])}</dd>
      </dl>
    </section>

    ${(lead._contacts || []).length ? `
    <section>
      <h3>Buyer contacts (from the agent)</h3>
      ${(lead._contacts || []).map((c) => `
        <div class="note" style="margin-bottom:8px">
          <strong>${esc(c["Name"] || "—")}</strong> · ${esc(c["Title"] || "")} <span class="pill">${esc(c["Role"] || "")}</span><br>
          <a href="mailto:${esc(c["Email"])}">${esc(c["Email"])}</a>
          <span class="muted">(${esc(c["Verification"] || "")}${c["OK to cold email"] === "No" ? ", no cold email" : ""})</span><br>
          <span class="muted">${esc(c["Why this person"] || "")}</span>
          ${c["Email"] !== lead["Primary email"] ? `<div style="margin-top:6px"><button class="btn small" data-use-email="${esc(c["Email"])}">Use as primary email</button></div>` : ""}
        </div>`).join("")}
    </section>` : ""}

    <section>
      <h3>What to offer</h3>
      <p><strong>${esc(lead["Recommended products"] || "")}</strong></p>
      <p class="note">${esc(lead["Pitch notes"] || "")}</p>
      <div class="links">${links.map((l) => `<a href="${esc(l)}" target="_blank" rel="noopener">${esc(l)}</a>`).join("")}</div>
    </section>

    <section>
      <h3>About the company</h3>
      <dl class="kv">
        <dt>Industry</dt><dd>${esc(lead.Industry || "")}</dd>
        <dt>Employees</dt><dd>${esc(lead.Employees || "—")}</dd>
        <dt>Segment</dt><dd>${esc(lead.Segment || "")}</dd>
        <dt>First sent</dt><dd>${fmtDate(lead["First sent"]) || "—"}</dd>
        <dt>Reply date</dt><dd>${fmtDate(lead["Reply date"]) || "—"}</dd>
      </dl>
      <p class="muted" style="font-size:13px;line-height:1.5">${esc(lead["Company description"] || "")}</p>
    </section>`;
  $("#drawer").classList.add("open");
  $("#drawer").setAttribute("aria-hidden", "false");
  $("#scrim").hidden = false;
  document.querySelectorAll("#leads tbody tr").forEach((tr) => tr.classList.toggle("selected", tr.dataset.id === lead.ID));

  $("#d-close").onclick = closeDrawer;
  $("#d-compose") && ($("#d-compose").onclick = () => openCompose(lead));
  document.querySelectorAll("#drawer [data-action]").forEach((b) => (b.onclick = () => runAction(lead, b.dataset.action)));
  document.querySelectorAll("#drawer [data-use-email]").forEach(
    (b) => (b.onclick = () => saveFields(lead, { "Primary email": b.dataset.useEmail })),
  );
  $("#d-save").onclick = () =>
    saveFields(lead, {
      Outcome: $("#d-outcome").value,
      Owner: $("#d-owner").value,
      "Primary email": $("#d-email").value.trim(),
      Notes: $("#d-notes").value.trim(),
    });
}

function closeDrawer() {
  state.selected = null;
  $("#drawer").classList.remove("open");
  $("#drawer").setAttribute("aria-hidden", "true");
  $("#scrim").hidden = true;
  document.querySelectorAll("#leads tbody tr.selected").forEach((tr) => tr.classList.remove("selected"));
}

function replaceLead(updated) {
  const i = state.rows.findIndex((r) => r.ID === updated.ID);
  if (i >= 0) state.rows[i] = updated;
  render();
  openDrawer(updated);
}

async function runAction(lead, action, extra = {}) {
  if (action === "reset" && !confirm(`Clear all send tracking for ${lead.Company}?`)) return;
  try {
    const { lead: updated } = await api("/api/action", { id: lead.ID, action, ...extra });
    replaceLead(updated);
    toast(`${lead.Company}: ${updated["Send status"]} — saved to Excel`);
    return updated;
  } catch (e) {
    toast(e.message, true);
  }
}

async function saveFields(lead, fields) {
  const changes = {};
  for (const [k, v] of Object.entries(fields)) if ((lead[k] ?? "") !== v) changes[k] = v;
  if (!Object.keys(changes).length) return toast("Nothing changed");
  try {
    const { lead: updated } = await api("/api/update", { id: lead.ID, changes, label: "Edited " + Object.keys(changes).join(", ") });
    replaceLead(updated);
    toast("Saved to Excel");
  } catch (e) {
    toast(e.message, true);
  }
}

/* ------------------------------------------------------------------ compose */
function firstProduct(lead) {
  return (lead["Recommended products"] || "").split(",")[0].trim() || "Moringa Powder";
}

function productList(lead) {
  const list = (lead["Recommended products"] || "").split(",").map((s) => s.trim()).filter(Boolean).slice(0, 3);
  return list.length > 1 ? list.slice(0, -1).join(", ") + " and " + list.at(-1) : list[0] || "botanical powders";
}

function countryLine(lead) {
  const c = lead.Country;
  if (c === "United States") return "\n• For US buyers we can discuss the per-lot test reports you need (heavy metals, microbial, pesticide residues) before you commit.";
  if (["United Arab Emirates", "Saudi Arabia", "Qatar", "Oman", "Kuwait", "Bahrain", "Malaysia", "Indonesia"].includes(c))
    return "\n• If you need Halal documentation, tell us and we will confirm what is available for your product.";
  return "";
}

function template(lead, step, senderKey) {
  const s = SENDERS[senderKey];
  const p1 = firstProduct(lead);
  const link = lead["Product link 1"] || `https://${COMPANY.site}`;
  const europe = EUROPE.includes(lead.Region);
  const found = europe ? `I found ${lead.Company}'s contact address on your website and am writing because ` : "I'm writing because ";
  const signature = `Best regards,\n${s.name}\nSheetal Aromatics, supplier & exporter since 2005\n${s.phone} (phone/WhatsApp) · ${COMPANY.email}\n${COMPANY.site}\n${COMPANY.address}`;
  const optOut = `\n\nIf you'd rather not hear from us, just reply "unsubscribe" and we won't email you again.`;
  const consent = lead.Channel === "Email (consent request)";

  if (consent) {
    return {
      subject: `May we send you ${p1} supply details?`,
      body: `Hello ${lead.Company} team,\n\nI'm ${s.name} from Sheetal Aromatics, a supplier and exporter of botanical raw materials in Ahmedabad, India. ${found.trim() ? found + "your range looks like a fit for " + productList(lead) + "." : ""}\n\nBefore sending any offers, may we email you specifications and availability for ${p1}? A simple "yes" is enough; if we don't hear back, we won't write again.\n\n${signature}`,
    };
  }
  if (step === 1) {
    return {
      subject: `${p1} supply from India: specs and samples for ${lead.Company}`,
      body: `Hello ${lead.Company} team,\n\nI'm ${s.name} from Sheetal Aromatics in Ahmedabad, India. We have supplied raw materials since 2005 and export to buyers in 5+ countries (Importer Exporter Code 0805014608). ${found}your range looks like a fit for ${productList(lead)}.\n\nHow we work with new buyers:\n• We quote against your own specification (grade, mesh size, moisture, marker content).\n• COA and SDS are provided; other documents are confirmed per order.\n• Sample first, then a trial lot, then regular orders, on EXW, FOB or CIF terms.${countryLine(lead)}\n\nWould a specification sheet and a sample of ${p1} be useful? If so, tell me the grade and the approximate quantity you buy, and I'll come back with availability.\n\nProduct details: ${link}\n\n${signature}${optOut}`,
    };
  }
  if (step === 2) {
    return {
      subject: `Re: ${p1} supply from India: specs and samples for ${lead.Company}`,
      body: `Hello again,\n\nFollowing up on my note about ${p1}. If you are reviewing suppliers this quarter, I can send our specification sheet and arrange a sample against your requirements, so you can compare it with your current material.\n\nIs there someone in purchasing or product development I should speak to instead?\n\n${signature}${optOut}`,
    };
  }
  return {
    subject: `Re: ${p1} supply from India: specs and samples for ${lead.Company}`,
    body: `Hello,\n\nI won't keep filling your inbox, so this is my last note for now. If ${p1} or ${productList(lead)} come up on your sourcing list later, just reply to this email and we'll pick it up from there.\n\nThank you for your time.\n\n${signature}${optOut}`,
  };
}

function openCompose(lead) {
  const step = Math.min(Number(lead["Sequence step"] || 0) + 1, 3);
  const sender = lead.Owner || "Vidhan";
  $("#c-to").value = lead["Primary email"] || "";
  $("#c-sender").value = SENDERS[sender] ? sender : "Vidhan";
  $("#c-step").value = String(step);
  $("#compose-title").textContent = `Email to ${lead.Company}`;
  const warn = [];
  if (lead["OK to cold email"] === "Check") warn.push("Check this address/rule before sending.");
  if (lead["Email type"] && lead["Email type"].startsWith("Free-mail")) warn.push("Free-mail address: confirm it belongs to the company.");
  if (lead["Mail server check"] && lead["Mail server check"] !== "OK") warn.push(`Mail server check: ${lead["Mail server check"]}.`);
  $("#c-warning").textContent = warn.join(" ");
  const fill = () => {
    const t = template(lead, Number($("#c-step").value), $("#c-sender").value);
    $("#c-subject").value = t.subject;
    $("#c-body").value = t.body;
  };
  fill();
  $("#c-step").onchange = fill;
  $("#c-sender").onchange = fill;
  $("#c-copy").onclick = async () => {
    await navigator.clipboard.writeText(`Subject: ${$("#c-subject").value}\n\n${$("#c-body").value}`);
    toast("Email copied");
  };
  $("#c-open").onclick = () => {
    const href = `mailto:${encodeURIComponent($("#c-to").value)}?subject=${encodeURIComponent($("#c-subject").value)}&body=${encodeURIComponent($("#c-body").value)}`;
    window.location.href = href;
  };
  $("#c-mark").onclick = async () => {
    const updated = await runAction(lead, "sent", { owner: $("#c-sender").value, subject: $("#c-subject").value });
    if (updated) $("#compose").close();
  };
  $("#compose").showModal();
}

/* ------------------------------------------------------------------- events */
$("#tabs").addEventListener("click", (e) => {
  const b = e.target.closest(".tab");
  if (!b) return;
  state.view = b.dataset.view;
  render();
});
["#f-search", "#f-country", "#f-status", "#f-fit", "#f-owner"].forEach((s) => $(s).addEventListener("input", renderTable));
document.querySelector("#leads thead").addEventListener("click", (e) => {
  const th = e.target.closest("th");
  if (!th) return;
  const key = th.dataset.sort;
  state.sort = { key, dir: state.sort.key === key && state.sort.dir === "desc" ? "asc" : "desc" };
  renderTable();
});
document.querySelector("#leads tbody").addEventListener("click", (e) => {
  const tr = e.target.closest("tr[data-id]");
  if (!tr) return;
  const lead = state.rows.find((r) => r.ID === tr.dataset.id);
  if (lead) openDrawer(lead);
});
$("#scrim").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && $("#drawer").classList.contains("open") && !$("#compose").open) closeDrawer();
});
$("#refresh").addEventListener("click", () => load().then(() => toast("Reloaded from Excel")));
$("#agent-push").addEventListener("click", async () => {
  try {
    const r = await api("/api/agent/push", {});
    toast(`Sent ${r.sent} companies to the agent (${r.written} saved there).`);
  } catch (e) {
    toast(e.message, true);
  }
});
$("#agent-pull").addEventListener("click", async () => {
  try {
    const r = await api("/api/agent/pull", {});
    toast(`${r.contacts} contacts pulled · ${r.primaryFilled} primary emails filled · ${r.unsubscribed} unsubscribed`);
    await load();
  } catch (e) {
    toast(e.message, true);
  }
});
// Pick up edits made directly in Excel when you come back to the tab.
document.addEventListener("visibilitychange", () => document.visibilityState === "visible" && load());

load(false);
