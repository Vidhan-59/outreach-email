"""Rank importing countries for a cluster using the free UN Comtrade public preview API (no key, no cost).

Usage:  python tools/lead_run/comtrade.py <cluster-slug> [--codes 290621,291539] [--top 15]
Prints: imports 2021/2023/2024 (US$M), growth, India's share, and whether the cluster already ran there.
Blocked countries (Germany, Canada, sanctioned) are left out.
"""
import argparse
import csv
import json
import sys
import time
import urllib.request

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from common import RUNS, country_info, find_cluster  # noqa: E402

API = "https://comtradeapi.un.org/public/v1/preview/C/A/HS?reporterCode=&period={y}&partnerCode={p}&cmdCode={c}&flowCode=M"
YEARS = ["2021", "2023", "2024"]
SKIP_REPORTERS = {"0", "97", "699", "899", "490"}   # world, EU aggregate, India itself, unspecified, Other Asia nes


def get(url):
    err = None
    for i in range(4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "lead-run/1.0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except Exception as e:  # noqa: BLE001
            err = e
            time.sleep(3 * (i + 1))
    raise SystemExit(f"Comtrade request failed: {err}")


def covered_markets(cluster_id):
    log = RUNS / "run-log.csv"
    if not log.exists():
        return set()
    with open(log, encoding="utf-8") as f:
        return {m.strip().lower() for r in csv.DictReader(f) if r["cluster"] == cluster_id for m in r["markets"].split(";")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cluster")
    ap.add_argument("--codes", help="comma-separated 6-digit HS codes (default: the cluster's)")
    ap.add_argument("--top", type=int, default=15)
    a = ap.parse_args()
    c = find_cluster(a.cluster)
    codes = a.codes.split(",") if a.codes else (c.get("comtrade_codes") or sorted(set(c.get("hs", {}).values())))
    if not codes:
        raise SystemExit(f"{c['id']} has no HS codes yet. Propose them first (HS_UNVERIFIED) and pass --codes.")
    names = {str(r["reporterCode"]): r.get("reporterDesc") or r.get("text")
             for r in get("https://comtradeapi.un.org/files/v1/app/reference/Reporters.json").get("results", [])}
    val = {}
    for code in codes:
        for y in YEARS:
            for p in ("0", "699"):
                for x in get(API.format(y=y, p=p, c=code)).get("data", []):
                    k = (code, y, p, str(x["reporterCode"]))
                    val[k] = max(val.get(k, 0), x.get("primaryValue") or 0)
                time.sleep(1.2)
    covered = covered_markets(c["id"])
    rows = []
    for rep in {k[3] for k in val} - SKIP_REPORTERS:
        name = names.get(rep, rep)
        info = country_info(name)
        if info.get("block"):
            continue
        t = lambda y, p: sum(val.get((cd, y, p, rep), 0) for cd in codes)  # noqa: E731
        w21, w23, w24 = t("2021", "0"), t("2023", "0"), t("2024", "0")
        latest, india = (w24, t("2024", "699")) if w24 else (w23, t("2023", "699"))
        if latest < 1e6:
            continue
        rows.append((info.get("name") or name, w21, w23, w24, (latest / w21 - 1) * 100 if w21 else 0,
                     100 * india / latest if latest else 0, info.get("ok", "Check"), info["name"].lower() in covered))
    rows.sort(key=lambda r: -max(r[2], r[3]))
    print(f"{c['id']} {c['name']}: imports of HS {', '.join(codes)} (US$ millions; India share = imports from India)")
    print(f"{'country':24}{'2021':>8}{'2023':>8}{'2024':>8}{'growth%':>9}{'India%':>8}  email  done")
    for r in rows[:a.top]:
        print(f"{r[0][:23]:24}{r[1]/1e6:8.1f}{r[2]/1e6:8.1f}{r[3]/1e6:8.1f}{r[4]:9.0f}{r[5]:8.1f}  {r[6]:5}  {'yes' if r[7] else ''}")
    print("Note: 2024 can be missing for some countries (shown as 0.0); growth then uses 2023. Broad catch-all HS codes inflate totals.")


if __name__ == "__main__":
    main()
