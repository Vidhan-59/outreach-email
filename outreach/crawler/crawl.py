"""Polite crawler for one company website: published emails, page text for product matching. Free (plain HTTP).

Rules it keeps (light on every site):
  - identifies itself honestly (User-Agent with Sheetal's site and contact address)
  - robots.txt is read only when config "respect_robots" is true (off by default: the crawler visits a few public
    pages per company, like a person reading the contact page)
  - one request at a time per site, with a delay; at most a handful of pages, a request cap and a time budget per
    site (the budget also covers slow downloads)
  - backs off at once when a site pushes back (403/429/503): that site is left alone for this run, never retried
    with a disguised identity or another scheme
  - stays on the company's own domain; never logs in, never submits forms
  - an email counts only if it appears on a page this crawler fetched (so nothing is guessed or invented)
"""
import html
import logging
import re
import time
import urllib.robotparser
from urllib.parse import unquote, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

log = logging.getLogger(__name__)

# Standard bot format (like Googlebot's): honest about who is crawling. Sites that refuse bots are skipped, not tricked.
# BOT_NAME is the token robots.txt rules are written for ("User-agent: SheetalAromaticsLeadBot").
BOT_NAME = "SheetalAromaticsLeadBot"
UA = f"Mozilla/5.0 (compatible; {BOT_NAME}/1.0; +https://www.sheetalaromatics.com; info@sheetalaromatics.com)"
# Addresses inside scripts and JSON are often escaped: "\u003einfo@acme.com" is ">info@acme.com", not "u003einfo@".
JS_ESCAPE = re.compile(r"\\(?:u00([0-9a-fA-F]{2})|x([0-9a-fA-F]{2}))")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}")
OBFUSCATION = [(re.compile(r"\s*[\[\(\{]\s*(?:at|@)\s*[\]\)\}]\s*", re.I), "@"),
               (re.compile(r"\s*[\[\(\{]\s*(?:dot|\.)\s*[\]\)\}]\s*", re.I), ".")]
# Pages worth visiting, best first. Matched against the link's URL and its text.
PAGE_PRIORITY = [
    re.compile(r"contact|kontakt|contacto|contatti|contato|get-in-touch|reach-us", re.I),
    re.compile(r"impressum|imprint|legal-notice|mentions-legales|aviso-legal", re.I),
    re.compile(r"purchas|procure|sourcing|supplier|vendor|buying", re.I),
    re.compile(r"about|company|who-we-are|team|leadership|management|people|our-story", re.I),
    re.compile(r"products?|catalog|catalogue|portfolio|range|ingredients|raw-materials|chemicals|fragrance|flavou?r|botanical", re.I),
]
FALLBACK_PATHS = ["/contact", "/contact-us", "/about", "/about-us"]
SKIP_LINK = re.compile(r"\.(pdf|jpe?g|png|gif|svg|webp|zip|rar|docx?|xlsx?|pptx?|mp4|mp3|avi)(\?|#|$)|^(mailto|tel|javascript):|"
                       r"/(cart|checkout|login|signin|account|wp-admin|search)\b", re.I)
JUNK_EMAIL = re.compile(r"(example\.|sentry|wixpress|godaddy|@domain\.|@email\.|yourdomain|yourcompany|squarespace|shopify|"
                        r"cloudflare|w3\.org|schema\.org|googleapis|\.(png|jpe?g|gif|webp|svg|css|js)$)", re.I)


def registrable(host):
    """acme.com from www.acme.com / shop.acme.co.uk -> acme.co.uk (good enough without a suffix list)."""
    host = (host or "").lower().split(":")[0]
    host = re.sub(r"^www\d?\.", "", host)
    parts = host.split(".")
    if len(parts) >= 3 and re.fullmatch(r"(co|com|org|net|ac|gov|edu|ne|or)", parts[-2]) and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:]) if len(parts) >= 2 else host


def same_site(url, root):
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:                                   # malformed URL (bad port, broken IPv6...)
        return False
    return bool(root) and (host == root or host.endswith("." + root))


def page_key(url):
    """One key per page: http/https, www., case of the host and a trailing slash don't make a new page."""
    u = urlparse(url)
    host = re.sub(r"^www\d?\.", "", (u.hostname or "").lower())
    return f"{host}{u.path.rstrip('/') or '/'}{'?' + u.query if u.query else ''}"


def link_label(href, text):
    """What a link is about: its path, query and text. Not the host: on contactlens.com every link says "contact"."""
    u = urlparse(href)
    return f"{u.path} {u.query} {text}"


def decode_cfemail(hexstr):
    try:
        key = int(hexstr[:2], 16)
        return "".join(chr(int(hexstr[i:i + 2], 16) ^ key) for i in range(2, len(hexstr), 2))
    except ValueError:
        return ""


def emails_in(raw_html, soup):
    found = set()
    for a in soup.select("a[href^=mailto], a[href^=MAILTO]"):
        addr = a.get("href", "")[7:].split("?")[0]
        found.add(html.unescape(addr))
    for el in soup.select("[data-cfemail]"):
        found.add(decode_cfemail(el.get("data-cfemail", "")))
    text = JS_ESCAPE.sub(lambda m: chr(int(m.group(1) or m.group(2), 16)), html.unescape(raw_html))
    for pattern, repl in OBFUSCATION:
        text = pattern.sub(repl, text)
    found.update(EMAIL_RE.findall(text))
    out = set()
    for e in found:
        # mailto links are URL-encoded ("mailto:%20trading@..."): decode, then trim spaces and stray dots
        e = unquote(e).strip().strip(".").lower()
        e = re.sub(r"^(?:%[0-9a-f]{2})+", "", e)
        if EMAIL_RE.fullmatch(e) and not JUNK_EMAIL.search(e):
            out.add(e)
    return out


def _empty_result():
    return {"ok": False, "root": "", "pages": [], "emails": {}, "text": "", "error": "", "site_name": ""}


def site_name(soup) -> str:
    """The company's name as its home page gives it: og:site_name, else the clearest part of the <title>."""
    og = soup.find("meta", attrs={"property": "og:site_name"})
    if og and og.get("content", "").strip():
        return og["content"].strip()[:80]
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    parts = [p.strip() for p in re.split(r"\s+[|\-–—:·]\s+", title) if p.strip()]
    generic = re.compile(r"^(home|homepage|welcome|accueil|inicio|startseite|index)$", re.I)
    parts = [p for p in parts if not generic.match(p)]
    return min(parts, key=len)[:80] if parts else ""


def fetch_page(url: str, cfg: dict, seconds: float = 25) -> tuple[str | None, str]:
    """One page (a member directory, an exhibitor list), fetched like the crawler fetches: same identity, same
    size and time limits. Returns (html or None, final url)."""
    c = Crawler(cfg)
    c.deadline = time.monotonic() + seconds
    try:
        return c._get(url)
    finally:
        c.session.close()


class Crawler:
    def __init__(self, cfg):
        self.cfg = cfg
        self.session = requests.Session()
        # */* last: some servers answer 406 to a client that only accepts HTML
        self.session.headers.update({"User-Agent": UA, "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5",
                                     "Accept-Language": "en;q=0.9,*;q=0.5"})
        self.pushback = None
        self.requests_made = 0
        self.deadline = float("inf")

    PUSHBACK = {403, 429, 503}

    def _get(self, url):
        self.requests_made += 1
        r = self.session.get(url, timeout=self.cfg["timeout_seconds"], stream=True, allow_redirects=True)
        ctype = r.headers.get("Content-Type", "").lower()
        if r.status_code in self.PUSHBACK:
            self.pushback = r.status_code               # the site is refusing or overloaded: stop visiting it
        # No Content-Type at all is common on small sites: read it and let the parser decide.
        if r.status_code >= 400 or (ctype and "html" not in ctype and "text" not in ctype):
            r.close()
            return None, r.url
        body = b""
        for chunk in r.iter_content(65536):
            body += chunk
            # the read timeout is per chunk, so a server that trickles bytes is cut off by the site's time budget
            if len(body) > self.cfg["max_bytes"] or time.monotonic() > self.deadline:
                break
        r.close()
        # Header charset if given, else the page's own <meta charset>, else UTF-8 (the web's default today).
        enc = r.encoding if "charset" in ctype.lower() else None
        if not enc:
            m = re.search(rb'<meta[^>]+charset=["\']?([\w-]+)', body[:4096], re.I)
            enc = m.group(1).decode("ascii", "ignore") if m else "utf-8"
        try:
            return body.decode(enc, "replace"), r.url
        except LookupError:
            return body.decode("utf-8", "replace"), r.url

    def _robots(self, base):
        rp = urllib.robotparser.RobotFileParser()
        if not self.cfg.get("respect_robots", False):
            rp.parse([])                                  # empty rules: every page allowed
            return rp
        try:
            r = self.session.get(urljoin(base, "/robots.txt"), timeout=self.cfg["timeout_seconds"])
            rp.parse(r.text.splitlines() if r.status_code == 200 else [])
        except requests.RequestException:
            rp.parse([])
        return rp

    def crawl(self, website, hint_urls=()):
        """Returns {ok, root, pages: [url], emails: {email: first page url}, text, error}, plus
        html: [(url, page html)] when cfg["keep_html"] is set.

        Never raises: one odd website (a malformed link, an encoding the parser chokes on) must not stop a whole
        search, so anything unexpected becomes this site's error."""
        try:
            return self._crawl(str(website or ""), hint_urls)
        except Exception as e:                            # noqa: BLE001 - reported per site, logged with traceback
            log.warning("Crawl of %s failed: %s", website, e, exc_info=True)
            result = _empty_result()
            result["error"] = f"crawler error ({type(e).__name__})"
            return result
        finally:
            self.session.close()                          # no sockets left open per site

    def _crawl(self, website, hint_urls):
        result = _empty_result()
        self.pushback = None
        self.requests_made = 0
        self.deadline = time.monotonic() + self.cfg.get("max_seconds_per_site", 60)
        site = website.strip()
        if not site:
            result["error"] = "no website"
            return result
        if not re.match(r"^https?://", site, re.I):
            site = "https://" + site
        home, final = None, site
        attempts = [site]
        if site.lower().startswith("https://"):
            attempts.append("http://" + site[8:])        # old sites without a certificate
        for attempt in attempts:
            try:
                home, final = self._get(attempt)
            except requests.RequestException as e:
                result["error"] = f"{type(e).__name__}"
                continue
            if home is not None or self.pushback:         # read it, or refused: never ask again another way
                break
        if home is None:
            result["error"] = (f"site refused the crawler (HTTP {self.pushback})" if self.pushback
                               else result["error"] or "home page not reachable")
            return result
        root = registrable(urlparse(final).hostname)
        result["root"] = root
        base = f"{urlparse(final).scheme}://{urlparse(final).hostname}"
        robots = self._robots(base)
        if not robots.can_fetch(BOT_NAME, final):
            result["error"] = "robots.txt disallows crawling"
            return result

        texts, visited = [], set()

        def absorb(url, page_html):
            if self.cfg.get("keep_html"):                 # for readers that need the markup (tools/sellbird_bridge)
                result.setdefault("html", []).append((url, page_html))
            soup = BeautifulSoup(page_html, "lxml")
            for e in emails_in(page_html, soup):
                result["emails"].setdefault(e, url)
            for tag in soup(["script", "style", "noscript", "svg"]):
                tag.decompose()
            texts.append(soup.get_text(" ", strip=True)[:200_000])
            result["pages"].append(url)
            return soup

        soup = absorb(final, home)
        result["site_name"] = site_name(soup)
        visited.update({page_key(final), page_key(site)})

        # Rank the home page's own links, then add hint URLs from discovery and common fallbacks.
        ranked = []
        for a in soup.find_all("a", href=True):
            try:
                href = urljoin(final, a["href"].strip()).split("#")[0]
            except ValueError:                            # malformed href
                continue
            if SKIP_LINK.search(href) or not same_site(href, root):
                continue
            label = link_label(href, a.get_text(" ", strip=True))
            for rank, pattern in enumerate(PAGE_PRIORITY):
                if pattern.search(label):
                    ranked.append((rank, href))
                    break
        queue = [str(u).strip() for u in hint_urls if u and str(u).strip().lower().startswith("http")]
        queue = [u for u in queue if same_site(u, root) and not SKIP_LINK.search(u)]
        queue += [h for _, h in sorted(ranked, key=lambda x: x[0])]
        if not any(PAGE_PRIORITY[0].search(urlparse(u).path) for u in queue):
            queue += [urljoin(base, p) for p in FALLBACK_PATHS[:2]]

        # Failed requests (404s, timeouts) count too, so a broken site isn't asked for page after page.
        max_requests = self.cfg["max_pages_per_site"] * 2
        for url in queue:
            if len(result["pages"]) >= self.cfg["max_pages_per_site"] or self.pushback \
                    or self.requests_made >= max_requests or time.monotonic() > self.deadline:
                break
            key = page_key(url)
            if key in visited or not robots.can_fetch(BOT_NAME, url):
                continue
            visited.add(key)
            time.sleep(self.cfg["delay_seconds"])
            try:
                page, got = self._get(url)
            except (requests.RequestException, ValueError, UnicodeError):   # bad link or host name: skip that page
                continue
            got_key = page_key(got)
            if page is not None and same_site(got, root) and (got_key == key or got_key not in visited):
                visited.add(got_key)                      # a redirect to a page already read is not read twice
                absorb(got, page)

        result["text"] = "\n".join(texts)
        result["ok"] = True
        return result
