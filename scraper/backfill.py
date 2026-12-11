"""Adds old prices from the Internet Archive (Wayback Machine) to docs/data/products.json.

  python scraper/backfill.py probe 15   # show what the archive has for 15 products, change nothing
  python scraper/backfill.py run        # fetch and merge for every tracked product

Archived points are stored with a 4th field "a" so the site can show them as archive dots.
"""
import asyncio
import json
import re
import sys
import time
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
CDX = "https://web.archive.org/cdx/search/cdx"
MAX_SNAPS = 40          # per product, spread over time
CONCURRENCY = 4
TIME_BUDGET = 270 * 60  # stop and save before the GitHub job limit; next run continues
UA = {"User-Agent": "xcite-price-history-research/1.0 (github.com/eid906/xcite-tracker)"}

PRICE_PATTERNS = [
    re.compile(r'itemprop="price"\s+content="([\d.]+)"', re.I),
    re.compile(r'product:price:amount"\s+content="([\d.]+)"', re.I),
    re.compile(r'"@type"\s*:\s*"Offer"[^}]*?"price"\s*:\s*"?([\d.]+)', re.I),
]
WAS_PATTERNS = [
    re.compile(r'line-through[^>]*>\s*([\d,]+\.\d{1,3})\s*KD', re.I),
]
KD = re.compile(r'([\d,]+\.\d{1,3})\s*(?:KD|K\.D|د\.ك)')


def extract(html):
    price = was = None
    how = None
    for pat in PRICE_PATTERNS:
        m = pat.search(html)
        if m:
            try:
                v = float(m.group(1))
                if v > 0:
                    price, how = v, pat.pattern[:25]
                    break
            except ValueError:
                pass
    for pat in WAS_PATTERNS:
        m = pat.search(html)
        if m:
            try:
                v = float(m.group(1).replace(",", ""))
                if price and v > price:
                    was = v
            except ValueError:
                pass
    return price, was, how


async def get(session, url, params=None, tries=5):
    for i in range(tries):
        try:
            async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=60)) as r:
                if r.status in (429, 503):
                    await asyncio.sleep(10 * (i + 1))
                    continue
                if r.status != 200:
                    return None
                return await r.text(errors="ignore")
        except Exception:
            await asyncio.sleep(3 * (i + 1))
    return None


async def snapshots(session, url):
    txt = await get(session, CDX, {
        "url": url, "output": "json", "fl": "timestamp,statuscode",
        "filter": "statuscode:200", "collapse": "timestamp:8",
    })
    if not txt:
        return []
    try:
        rows = json.loads(txt)[1:]
    except Exception:
        return []
    ts = [r[0] for r in rows]
    if len(ts) > MAX_SNAPS:  # spread evenly over time
        step = len(ts) / MAX_SNAPS
        ts = [ts[int(i * step)] for i in range(MAX_SNAPS)]
    return ts


async def product_history(session, sem, url):
    async with sem:
        ts = await snapshots(session, url)
        out = []
        for t in ts:
            html = await get(session, f"https://web.archive.org/web/{t}id_/{url}")
            if not html:
                continue
            price, was, how = extract(html)
            if price:
                out.append([f"{t[:4]}-{t[4:6]}-{t[6:8]}", round(price, 3), round(was, 3) if was else None, "a"])
            await asyncio.sleep(0.5)
        return url, ts, out


def merge(p, points):
    today = p["history"]
    first_live = today[0][0] if today else "9999"
    old = [x for x in points if x[0] < first_live]
    combined = sorted(old + today, key=lambda x: x[0])
    h = []
    for x in combined:  # keep only changes
        if h and h[-1][1:3] == x[1:3]:
            continue
        h.append(x)
    p["history"] = h
    return len(old)


async def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "probe"
    db = json.loads((DATA / "products.json").read_text(encoding="utf-8"))
    items = list(db["products"].items())
    if mode == "run":  # skip products already checked in an earlier run
        items = [kv for kv in items if not kv[1].get("archive_checked")]
        print(f"{len(items)} products left to check")
    if mode == "probe":
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 15
        # most likely to be archived: iPhones, PlayStation, big TVs
        items.sort(key=lambda kv: (kv[1]["category"] not in ("آيفون", "بلايستيشن"), kv[0]))
        items = items[:n]
    sem = asyncio.Semaphore(CONCURRENCY)
    t0 = time.time()
    added = found = 0
    async with aiohttp.ClientSession(headers=UA) as session:
        tasks = [product_history(session, sem, p["url"]) for _, p in items]
        by_url = {p["url"]: (pid, p) for pid, p in items}
        done = 0
        for fut in asyncio.as_completed(tasks):
            url, ts, pts = await fut
            done += 1
            pid, p = by_url[url]
            if mode == "probe":
                print(f"{p['name'][:50]} | snapshots={len(ts)} | prices={pts[:6]}")
                if ts and done <= 15:
                    async with sem:
                        html = await get(session, f"https://web.archive.org/web/{ts[-1]}id_/{url}")
                    if html:
                        print("   len", len(html), "url", url)
                        for m in list(re.finditer(r'price|KD', html, re.I))[:8]:
                            print("   CTX:", re.sub(r"\s+", " ", html[max(0, m.start() - 120): m.start() + 160]))
            else:
                p["archive_checked"] = True
                if pts:
                    found += 1
                    added += merge(p, pts)
            if mode == "run" and time.time() - t0 > TIME_BUDGET:
                print("Time budget reached; saving progress. Run again to continue.")
                break
            if done % 100 == 0:
                print(f"{done}/{len(items)} done, {found} with archive prices, {int(time.time() - t0)}s")
    if mode == "run":
        (DATA / "products.json").write_text(json.dumps(db, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"Added {added} archived price points to {found} products")


if __name__ == "__main__":
    asyncio.run(main())
