"""New companies without any AI: public member directories and exhibitor lists (seeds.json) name companies and
link to their websites. The crawler reads those pages, keeps the links that lead to companies' own websites, and
then checks each company's site like any other lead (email published on the site, products, score).

Seed pages are used in turn (least recently used first), so each search reads different directories.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .crawl import SKIP_LINK, registrable

SEEDS_FILE = Path(__file__).resolve().parent / "seeds.json"
# Links on directory pages that are never a member company's own website.
NOT_COMPANIES = re.compile(
    r"(^|\.)(facebook|fb|twitter|x|linkedin|instagram|youtube|youtu|tiktok|pinterest|flickr|vimeo|whatsapp|"
    r"google|goo|apple|microsoft|bing|wikipedia|wikimedia|wordpress|wix|squarespace|shopify|godaddy|cloudflare|"
    r"w3|schema|adobe|mailchimp|eventbrite|issuu|zoom|teams|t|bit|tinyurl|ow|lnkd|gstatic|googleapis|"
    r"europa|un|who|gov|nih|fda|epa|ifrafragrance|cookiebot|onetrust|hubspot|typeform|jotform|surveymonkey)\.[a-z.]+$",
    re.I)
GENERIC_TEXT = re.compile(r"^(website|web ?site|visit( (website|site|us))?|www|homepage|home page|more|more info|"
                          r"read more|link|click here|here|details|view|profile|go|open|\W*)$", re.I)


def load() -> dict:
    try:
        data = json.loads(SEEDS_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return {k: v for k, v in data.items() if not k.startswith("_") and isinstance(v, list)}


def pick(cluster_id: str, last_used: dict, n: int, blocked=lambda country: False) -> list[dict]:
    """Up to n seed pages for a product group, least recently used first."""
    found = [s for s in load().get(cluster_id, []) if s.get("url") and not blocked(s.get("country") or "")]
    order = sorted(range(len(found)), key=lambda i: (last_used.get(found[i]["url"], ""), i))
    return [found[i] for i in order[:n]]


def name_from_domain(dom: str) -> str:
    base = registrable(dom).split(".")[0]
    return " ".join(w.capitalize() for w in re.split(r"[-_]+", base) if w)


def company_links(html: str, page_url: str, skip_domains=()) -> list[dict]:
    """[{company, website, source_url}] for links on a directory page that lead to other organisations' own
    sites (one per domain, in page order)."""
    soup = BeautifulSoup(html, "lxml")
    own = registrable(urlparse(page_url).hostname or "")
    out, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        try:
            url = urljoin(page_url, href)
            host = (urlparse(url).hostname or "").lower()
        except ValueError:
            continue
        if not url.lower().startswith(("http://", "https://")) or not host or SKIP_LINK.search(url):
            continue
        dom = registrable(host)
        if (not dom or dom == own or dom in seen or NOT_COMPANIES.search(dom) or re.search(r"\.(gov|edu|mil|int)(\.|$)", host)
                or any(dom == s or dom.endswith("." + s) for s in skip_domains)):
            continue
        seen.add(dom)
        text = a.get_text(" ", strip=True)
        if not text or GENERIC_TEXT.match(text) or "." in text and " " not in text or len(text) > 80:
            text = (a.get("title") or "").strip() or name_from_domain(dom)
        out.append({"company": text[:80], "website": f"https://{host}", "source_url": page_url,
                    "name_from_domain": text == name_from_domain(dom)})
    return out
