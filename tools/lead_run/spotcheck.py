"""Quality check: re-open the sources of a random sample of leads and confirm what they claim (free; plain web fetch).

Usage:  python tools/lead_run/spotcheck.py <leads.json> [--share 0.15] [--min 3] [--seed N]
For each sampled lead it fetches source_url (and email_source_url / contact_source_url when different) and checks
that the claimed email, the contact's surname and, for product-level evidence, the first matched product appear.
Prints PASS / FAIL / UNREACHABLE per lead. Fix or remove failures, then run finalize.py again.
"""
import argparse
import html
import json
import random
import urllib.request


def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (lead-run spot check)"})
    with urllib.request.urlopen(req, timeout=40) as r:
        text = r.read().decode("utf-8", "replace")
    return html.unescape(text).lower().replace("[at]", "@").replace("(at)", "@")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("leads")
    ap.add_argument("--share", type=float, default=0.15)
    ap.add_argument("--min", type=int, default=3)
    ap.add_argument("--seed", type=int)
    a = ap.parse_args()
    leads = [l for l in json.load(open(a.leads, encoding="utf-8")) if not l.get("rejected_reason")]
    rnd = random.Random(a.seed)
    sample = rnd.sample(leads, min(len(leads), max(a.min, round(len(leads) * a.share))))
    for l in sample:
        checks = []
        if l.get("evidence_level") == "product" and l.get("products_matched"):
            first = (l["products_matched"] if isinstance(l["products_matched"], list) else l["products_matched"].split(","))[0]
            checks.append((l["source_url"], first.strip().lower().replace(" crystal", "").replace(" powder", "")))
        if l.get("business_email"):
            checks.append((l.get("email_source_url") or l["source_url"], l["business_email"].lower()))
        if l.get("contact_name"):
            checks.append((l.get("contact_source_url") or l["source_url"], l["contact_name"].split(",")[0].split()[-1].lower()))
        if not checks:
            checks.append((l["source_url"], l["company"].split()[0].lower().strip(",.")))
        pages, results = {}, []
        for url, term in checks:
            try:
                pages.setdefault(url, fetch(url))
                results.append((term, term in pages[url]))
            except Exception as e:  # noqa: BLE001
                results.append((term, f"unreachable: {str(e)[:60]}"))
        bad = [r for r in results if r[1] is not True]
        verdict = "PASS" if not bad else ("UNREACHABLE" if all(isinstance(r[1], str) for r in bad) else "FAIL")
        print(f"{verdict:12}{l['company'][:40]:42}" + "; ".join(f"{t}: {'ok' if v is True else ('missing' if v is False else v)}" for t, v in results))
    print(f"Checked {len(sample)} of {len(leads)} leads. Email addresses hidden by JavaScript/Cloudflare show as 'missing': check those by hand.")


if __name__ == "__main__":
    main()
