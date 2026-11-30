"""Which email to use for a lead, and how good the lead is. Pure functions (plus a cached DNS lookup)."""
from __future__ import annotations

import re
import subprocess
import sys
import threading
import time

from .leadrun import FREEMAIL, domain

# Never email these inboxes: privacy, HR/jobs (several languages), press, accounts, placeholders.
BAD_LOCAL = re.compile(
    r"^(no-?reply|donotreply|privacy|gdpr|dpo|data-?protection|datenschutz|legal|compliance|abuse|webmaster|"
    r"postmaster|jobs?|careers?|hr|recruit\w*|bewerbung\w*|karriere|stellen\w*|personal|vacatures?|empleo|"
    r"trabajo|candidatur\w*|lavora\w*|emploi|talent|press|presse|media|pr|investors?|ir|unsubscribe|accounts?|"
    r"ap|billing|invoices?|rechnung\w*|finance|example|test|user|name|email|your\.?name)$", re.I)
# 1 = buying inbox, 3 = general inbox, 4 = sales/service/regulatory inbox. 0 and 2 are people (see email_rank).
ROLE_RANK = [
    (re.compile(r"^(purchas|procure|sourcing|buying|buyer|supply|raw-?material|einkauf|compras|achats|acquisti|inkoop)", re.I), 1),
    (re.compile(r"^(info|contact|office|hello|enquir|inquir|general|mail|admin|kontakt|contacto|web)", re.I), 3),
    (re.compile(r"^(sales|export|import|orders?|customer|service|support|marketing|team|reception|cs|comercial|ventas|"
                r"vendas|verkauf|vertrieb|regulatory|quality|qa|qc|technical|lab|ecom|e-?shop|shop|store|online|care|"
                r"customercare)", re.I), 4),
]
REGIONAL = re.compile(r"^(india|china|usa|us|uk|europe|eu|asia|latam|mexico|mx|brasil|brazil|spain|espana|france|"
                      r"italy|germany|japan|korea|africa|mena|gcc|middle-?east|uae|dubai|international|intl|global|"
                      r"export)\d*$", re.I)
# Country-code domains of countries we must not cold-email (Germany, Canada, sanctioned countries).
BLOCKED_TLDS = (".de", ".ca", ".ir", ".kp", ".sy", ".cu", ".ru", ".by")
CONTACT_POINTS = {0: 15, 1: 12, 2: 12, 3: 8, 4: 5}
PERSON_RANKS = (0, 2)


def email_rank(email: str, contact_name: str | None = None) -> int | None:
    """Lower is better. None means never use this address."""
    local = email.split("@")[0]
    if BAD_LOCAL.match(local):
        return None
    tokens = [t for t in re.split(r"[^a-z]+", (contact_name or "").lower()) if len(t) >= 3]
    if tokens and any(t in local.lower() for t in tokens):
        return 0                                        # the named contact's own address
    for pattern, rank in ROLE_RANK:
        if pattern.match(local):
            return rank
    if REGIONAL.match(local):
        return 4                                        # a regional office desk (india@, usa@)
    brand, low = domain(email).split(".")[0], local.lower()
    if low == brand or (len(low) >= 4 and brand.startswith(low)):
        return 3                                        # company-name inbox (berje@berjeinc.com)
    return 2                                            # looks like a person (j.smith@)


def on_company_domain(email: str, root: str) -> bool:
    """Same domain, a subdomain, the same brand on another TLD, or a shortened brand domain
    (excellentiaint.com for excellentiainternational.com). The address must still be published on the site."""
    d = domain(email)
    a, b = d.split(".")[0], (root or "").split(".")[0]
    return bool(root) and (d == root or d.endswith("." + root) or a == b
                           or (min(len(a), len(b)) >= 6 and (a.startswith(b) or b.startswith(a))))


_mx_cache: dict[str, tuple[bool, float]] = {}
_mx_lock = threading.Lock()
MX_NEGATIVE_TTL = 3600          # a "no" (or a DNS hiccup) is re-checked after an hour; a "yes" is kept


def has_mx(dom: str) -> bool:
    """Free DNS check that the domain receives email (nslookup; no window when the app runs in the background)."""
    if not dom:
        return False
    with _mx_lock:
        hit = _mx_cache.get(dom)
    if hit and (hit[0] or time.monotonic() - hit[1] < MX_NEGATIVE_TTL):
        return hit[0]
    ok = _mx_lookup(dom)
    with _mx_lock:
        _mx_cache[dom] = (ok, time.monotonic())
    return ok


def _mx_lookup(dom: str) -> bool:
    """dnspython when installed (same answer on Windows, Linux and Vercel), else the system's nslookup."""
    try:
        import dns.exception
        import dns.resolver
    except ImportError:
        return _nslookup_mx(dom)
    try:
        answers = dns.resolver.resolve(dom, "MX", lifetime=20)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer, dns.resolver.NoNameservers, dns.exception.Timeout,
            dns.name.EmptyLabel, dns.name.LabelTooLong, ValueError):
        return False
    # a "null MX" (exchanger ".", RFC 7505) is a domain saying it accepts no email at all
    return any(str(r.exchange).rstrip(".") for r in answers)


def _nslookup_mx(dom: str) -> bool:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    try:
        out = subprocess.run(["nslookup", "-type=mx", dom], capture_output=True, text=True, timeout=30,
                             creationflags=flags).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return mail_exchangers_ok(out)


def mail_exchangers_ok(nslookup_output: str) -> bool:
    """True when nslookup lists a real mail server ("(root)" or "." is a null MX: no email accepted).
    Windows prints "mail exchanger = mx.acme.com", Linux "mail exchanger = 10 mx.acme.com."."""
    hosts = re.findall(r"mail exchanger\s*=\s*(?:\d+\s+)?(\S+)", nslookup_output, re.I)
    return any(h.strip().rstrip(".").lower() not in ("", "(root)") for h in hosts)


def registrable(host: str) -> str:
    from .crawl import registrable as _registrable
    return _registrable(host)


def usable_emails(site: dict, contact_name: str | None = None, requested: str | None = None) -> list[tuple[int, str, str]]:
    """[(rank, email, page)] seen on the company's own site and fit to use, best first.

    `requested` is the website the company was found with. When it redirects to another domain (an expired domain
    parked elsewhere, a site taken over by another firm), only emails on the requested domain count."""
    want = registrable(domain(requested)) if requested else ""
    redirected = bool(want) and want != site["root"]
    out = []
    for email, page in site["emails"].items():
        if FREEMAIL.search(email) or domain(email).endswith(BLOCKED_TLDS) or not on_company_domain(email, site["root"]):
            continue
        if redirected and not on_company_domain(email, want):
            continue
        rank = email_rank(email, contact_name)
        if rank is not None and has_mx(domain(email)):
            out.append((rank, email, page))
    return sorted(out)


def employees(estimate) -> int | None:
    nums = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", str(estimate or ""))][:2]
    return round(sum(nums) / len(nums)) if nums else None


def score(cluster: dict, lead: dict, site_products: list, claude_products: list, keyword_hits: list,
          rank: int, ok_to_email: str | None) -> tuple[int, dict]:
    """Same 100-point scale as /lead-run: fit 30, evidence 25, size 15, contact 15, market 15."""
    buyer_words = {w for bt in cluster.get("buyer_types", []) for w in re.findall(r"[a-z]{4,}", bt.lower())}
    bt = (lead.get("buyer_type") or "").lower()
    fit = 12 if buyer_words & set(re.findall(r"[a-z]{4,}", bt)) else 6 if bt else 0
    fit += min(18, 6 * len(site_products)) if site_products else (6 if claude_products else 0)
    fit += 4 if len(keyword_hits) >= 2 else 0
    if site_products:
        evidence = min(25, 20 + len(site_products) - 1)
    elif (lead.get("evidence_level") or "").lower() == "product" and claude_products:
        evidence = 12
    else:
        evidence = 12 if len(keyword_hits) >= 2 else 7 if keyword_hits else 3
    n = employees(lead.get("employees_estimate"))
    size = 8 if n is None else 15 if 10 <= n <= 500 else 10 if 500 < n <= 2000 else 6
    market = 13 if ok_to_email == "Yes" else 7 if ok_to_email == "Check" else 5
    breakdown = {"fit": min(fit, 30), "evidence": evidence, "size": size,
                 "contact": CONTACT_POINTS.get(rank, 0), "market": market}
    return sum(breakdown.values()), breakdown
