"""Discovery: asks Claude Code (headless, on your existing Claude plan) to find candidate buyer companies.

Claude only proposes companies and the pages it saw. Every email it mentions is re-checked by the crawler, which
keeps an address only if it really appears on the company's own site. Uses WebSearch and WebFetch, nothing paid:
ANTHROPIC_API_KEY is removed from the environment so the run can never fall back to pay-per-use API billing.
"""
from __future__ import annotations

import glob
import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import sys
from pathlib import Path

log = logging.getLogger(__name__)

BRIEF = """Research-only task for Sheetal Aromatics (Ahmedabad, India, est. 2005), a B2B supplier and exporter.
Do NOT send emails, submit forms, log in, or contact anyone. Use ONLY normal web search and public company websites,
public trade-fair exhibitor lists and public association member directories. NOT allowed: Hunter, Apollo, Prospeo or any
paid/registered data tool; IndiaMART, TradeIndia, Alibaba; fetching LinkedIn pages; anything behind a login.

GOAL: {n} real companies in {market} that BUY these products: {products}.
Ideal customer: {icp}
Buyer types: {buyer_types}
Evidence to look for: {evidence_hint}
Search ideas: {search_hints}

SKIP these companies, they are already on file: {known}

NOT a lead: recruiters, trade-fair organisers, associations themselves, nonprofits, media, consultants, research
institutes, retail shops, cafes, small brands that only resell finished goods, companies matched by keyword only,
likely competitors (they make our products themselves, especially other Indian suppliers), marketplaces and directories.

STRONGLY PREFER companies whose own website publishes a business email address (purchasing@, info@, a named person):
emails are what we need. For each company, open its contact page. Record an email only if you saw it on the
company's own site, with the page URL. Never guess or construct an email. Business switchboard phone only.

Opening line: one specific sentence for a first email based on what you learned about THIS company. Sheetal may only
claim: supplier & exporter from India since 2005; quotes against the buyer's specification; COA and SDS provided;
sample -> trial -> regular orders. Never claim manufacturing, a plant, GMP, FCC/USP, food grade, Halal, kosher,
organic or certifications.

Work efficiently: about {searches} searches, then open the candidates' sites. Stop when you have {n} companies.

Return ONLY a JSON array (no other text), one object per company:
{{"company": "", "website": "https://...", "country": "{market}", "city": "", "buyer_type": "",
 "employees_estimate": "", "description": "one sentence", "products_matched": "names from the product list",
 "demand_evidence": "what on their site shows they buy/use these", "evidence_level": "product|category",
 "source_url": "a page you opened", "contact_name": "", "designation": "", "contact_source_url": "",
 "business_email": "", "email_source_url": "", "phone": "", "opening_line": ""}}"""


class ClaudeNotFound(RuntimeError):
    pass


def run_claude(prompt: str, timeout_min: float, prefix: str) -> tuple[dict | None, str]:
    """Runs headless Claude Code with web search only. Returns (its JSON reply, "") or (None, why it failed).

    ANTHROPIC_API_KEY / AUTH_TOKEN are removed so the run can never fall back to pay-per-use API billing."""
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    try:
        cmd = [claude_bin(), "-p", "--output-format", "json", "--no-session-persistence",
               "--allowedTools", "WebSearch", "WebFetch"]
        with tempfile.TemporaryDirectory(prefix=prefix) as cwd:
            proc = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", cwd=cwd, env=env, timeout=timeout_min * 60,
                                  creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0)
    except subprocess.TimeoutExpired:
        return None, "timed out"
    except (ClaudeNotFound, OSError) as e:
        return None, f"Claude Code could not start: {e}"
    try:
        out = json.loads(proc.stdout or "")
    except json.JSONDecodeError:
        log.warning("Claude returned no JSON (exit %s): %s", proc.returncode, (proc.stderr or "").strip()[:300])
        return None, "Claude returned no usable answer (is Claude Code signed in?)"
    if not isinstance(out, dict):
        return None, "Claude returned an unexpected answer"
    if out.get("is_error"):
        return None, str(out.get("result"))[:300]
    return out, ""


def claude_bin():
    """The Claude Code CLI: CLAUDE_BIN, PATH, the standalone install, or the newest VS Code extension copy."""
    if os.environ.get("CLAUDE_BIN"):
        return os.environ["CLAUDE_BIN"]
    found = shutil.which("claude")
    if found:
        return found
    home = Path.home()
    local = home / ".local" / "bin" / "claude.exe"
    if local.exists():
        return str(local)
    copies = glob.glob(str(home / ".vscode" / "extensions" / "anthropic.claude-code-*" / "resources" / "native-binary" / "claude.exe"))

    def version(p):
        m = re.search(r"claude-code-(\d+)\.(\d+)\.(\d+)", p)
        return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)

    if copies:
        return max(copies, key=version)
    raise ClaudeNotFound("Claude Code CLI not found. Set CLAUDE_BIN to the path of claude.exe.")


def extract_json_array(text):
    fenced = re.findall(r"```(?:json)?\s*(\[.*?\])\s*```", text, re.S)
    for candidate in fenced + [text[text.find("["): text.rfind("]") + 1]]:
        try:
            data = json.loads(candidate)
            if isinstance(data, list):
                return [d for d in data if isinstance(d, dict)]
        except (json.JSONDecodeError, ValueError):
            continue
    return []


def discover(cluster: dict, product_names: list[str], market: str, known_names: list[str], n: int,
             timeout_min: int) -> tuple[list[dict], dict]:
    """Asks headless Claude Code for n candidate buyers in one market. Returns (candidates, meta)."""
    prompt = BRIEF.format(
        n=n, market=market, products=", ".join(product_names), icp=cluster["icp"],
        buyer_types=", ".join(cluster.get("buyer_types", [])), evidence_hint=cluster.get("evidence_hint", ""),
        search_hints="; ".join(h.replace("<country>", market) for h in cluster.get("search_hints", [])),
        known="; ".join(known_names) or "(none)", searches=max(8, n),
    )
    out, error = run_claude(prompt, timeout_min, "lead-daily-")
    if error:
        log.warning("Discovery for %s failed: %s", market, error)
        return [], {"error": error}
    leads = extract_json_array(str(out.get("result") or ""))
    for lead in leads:
        lead.setdefault("country", market)
    meta = {"turns": out.get("num_turns"), "duration_s": round((out.get("duration_ms") or 0) / 1000)}
    return leads, meta
