"""New companies without any AI: public member directories and exhibitor lists (seeds.json) name companies and
link to their websites. The crawler reads those pages, keeps the links that lead to companies' own websites, and
then checks each company's site like any other lead (email published on the site, products, score).

Seed pages are used in turn (least recently used first), so each search reads different directories. A seed can
list members on profile pages one click deeper ("profiles": the path those pages start with); the crawler then
reads a batch of profiles per search and takes the first company link on each.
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
    r"europa|un|who|gov|nih|fda|epa|ifrafragrance|cookiebot|onetrust|hubspot|typeform|jotform|surveymonkey|"
    r"sharepoint|calixx|wpengine|zenfolio|pscp|addtoany|cookiedatabase|tagembed|googletagmanager|hs-analytics|"
    r"hsforms|hubspotusercontent|hs-scripts|fao|cefic|fecc|federchimica|safelinks)\.[a-z.]+$",
    re.I)
GENERIC_TEXT = re.compile(
    r"^(?:(?:visit|visiter|visitar|bezoek|go to)\s+)?(?:(?:the|le|la|el|de|our|us|notre|onze)\s+)?"
    r"(?:site|website|web ?site|sitio(?: web)?|page|homepage|home page|webseite)?\s*(?:web)?$|"
    r"^(?:www|more|more info|read more|learn more|en savoir plus|lees meer|m[aá]s informaci[oó]n|link|click here|"
    r"here|details|view|profile|view profile|go|open|\W*)$", re.I)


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


def clean_name(text: str, dom: str) -> tuple[str, bool]:
    """A company name from a link's text, or from its domain when the text is a button label, a URL or junk.
    Returns (name, taken from the domain)."""
    text = re.sub(r"\s+", " ", text or "").strip()
    if (not text or GENERIC_TEXT.match(text) or len(text) > 80 or re.search(r"https?:|www\.|[{}<>]", text)
            or ("." in text and " " not in text)):
        return name_from_domain(dom), True
    return text, False


def profile_links(html: str, page_url: str, prefix: str) -> list[str]:
    """Links to the directory's own member profile pages (paths starting with `prefix`), in page order."""
    soup = BeautifulSoup(html, "lxml")
    page = urlparse(page_url)
    out = []
    for a in soup.find_all("a", href=True):
        try:
            url = urljoin(page_url, a["href"].strip()).split("#")[0]
            u = urlparse(url)
        except ValueError:
            continue
        if u.hostname == page.hostname and u.path.startswith(prefix) and u.path.rstrip("/") != page.path.rstrip("/") \
                and url not in out:
            out.append(url)
    return out


def company_links(html: str, page_url: str, skip_domains=(), first_only: bool = False) -> list[dict]:
    """[{company, website, source_url}] for links on a directory page that lead to other organisations' own
    sites (one per domain, in page order). first_only: a member's profile page, whose first such link is the
    member's own site."""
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
        name, from_domain = clean_name(a.get_text(" ", strip=True), dom)
        if from_domain and (a.get("title") or "").strip():
            name, from_domain = clean_name(a["title"], dom)
        out.append({"company": name, "website": f"https://{host}", "source_url": page_url,
                    "name_from_domain": from_domain})
        if first_only:
            break
    return out
