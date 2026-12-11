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
from urllib.parse import urlparse

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
CDX = "https://web.archive.org/cdx/search/cdx"
MAX_SNAPS = 15          # per product, spread over time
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
OOS_LABEL = re.compile(r'>\s*(Out of stock online|Out Of Stock|Out of stock|Discontinued|pdp_product_outofstock_label|pdp_product_discontinued_label)\s*<')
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


async def get(session, url, params=None, tries=5, timeout=60):
    for i in range(tries):
        try:
            async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                if r.status in (429, 503):
                    await asyncio.sleep(10 * (i + 1))
                    continue
                if r.status != 200:
                    return None
                return await r.text(errors="ignore")
        except Exception:
            await asyncio.sleep(10 * (i + 1))
    return None


async def bulk_index(session):
    """One paged CDX query for every archived Xcite product page (…/p) -> {product path: [timestamps]}."""
    index, resume, pages, complete = {}, None, 0, True
    while True:
        params = [("url", "xcite.com/"), ("matchType", "prefix"), ("output", "json"),
                  ("fl", "timestamp,original"), ("filter", "statuscode:200"),
                  ("filter", "original:.*/p/?$"), ("from", "2023"),
                  ("limit", "20000"), ("showResumeKey", "true")]
        if resume:
            params.append(("resumeKey", resume))
        txt = await get(session, CDX, params, tries=8, timeout=300)
        if txt is None:
            print("CDX index request failed; index is incomplete")
            complete = False
            break
        try:
            rows = json.loads(txt) if txt.strip() else []
        except Exception:
            print("CDX returned non-JSON:", txt[:200])
            break
        pages += 1
        resume = None
        if rows and rows[0] == ["timestamp", "original"]:
            rows = rows[1:]
        if len(rows) >= 2 and rows[-2] == [] and len(rows[-1]) == 1:
            resume = rows[-1][0]
            rows = rows[:-2]
        for r in rows:
            if len(r) < 2:
                continue
            ts, orig = r
            path = urlparse(orig).path.rstrip("/")
            index.setdefault(path, set()).add(ts[:8] + ts[8:14])
        print(f"index page {pages}: {len(rows)} rows, {len(index)} product pages so far")
        if not resume:
            break
        await asyncio.sleep(2)
    # one snapshot per day, spread over time
    out = {}
    for path, tss in index.items():
        byday = {}
        for t in sorted(tss):
            byday.setdefault(t[:8], t)
        ts = list(byday.values())
        if len(ts) > MAX_SNAPS:
            step = len(ts) / MAX_SNAPS
            ts = [ts[int(i * step)] for i in range(MAX_SNAPS)]
        out[path] = ts
    return out, complete


async def product_history(session, sem, url, ts):
    async with sem:
        out = []
        for t in ts:
            html = await get(session, f"https://web.archive.org/web/{t}id_/{url}")
            if not html:
                continue
            price, was, how = extract(html)
            avail = re.search(r'itemprop="availability"\s+content="[^"]*/(\w+)"', html, re.I)
            if (avail and avail.group(1).lower() in ("outofstock", "soldout", "discontinued")) or OOS_LABEL.search(html):
                continue  # an out-of-stock page's price is not a real selling price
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
    for x in combined:  # drop archive points that repeat the previous price; never drop live points
        if h and h[-1][1:3] == x[1:3] and len(x) > 3 and x[3] == "a":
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
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 15
    sem = asyncio.Semaphore(CONCURRENCY)
    t0 = time.time()
    added = found = 0
    async with aiohttp.ClientSession(headers=UA) as session:
        index, complete = await bulk_index(session)
        print(f"Archive has {len(index)} Xcite product pages ({int(time.time() - t0)}s)")
        todo = []
        for pid, p in items:
            ts = index.get(urlparse(p["url"]).path.rstrip("/"), [])
            if ts:
                todo.append((pid, p, ts))
            elif mode == "run" and complete:  # only skip next time if the index was complete
                p["archive_checked"] = True
        print(f"{len(todo)} of {len(items)} tracked products have archived copies, "
              f"{sum(len(t) for _, _, t in todo)} snapshots to read")
        if mode == "probe":
            todo = todo[:n]
        tasks = [asyncio.ensure_future(product_history(session, sem, p["url"], ts)) for _, p, ts in todo]
        by_url = {p["url"]: (pid, p) for pid, p, _ in todo}
        done = 0
        for fut in asyncio.as_completed(tasks):
            url, ts, pts = await fut
            done += 1
            pid, p = by_url[url]
            if mode == "probe":
                print(f"{p['name'][:50]} | snapshots={len(ts)} | prices={pts[:6]}")
            else:
                p["archive_checked"] = True
                if pts:
                    found += 1
                    added += merge(p, pts)
            if mode == "run" and time.time() - t0 > TIME_BUDGET:
                print("Time budget reached; saving progress. Run again to continue.")
                break
            if done % 50 == 0:
                print(f"{done}/{len(todo)} done, {found} with archive prices, {int(time.time() - t0)}s")
        for t in tasks:
            t.cancel()
    if mode == "run":
        (DATA / "products.json").write_text(json.dumps(db, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"Added {added} archived price points to {found} products")


if __name__ == "__main__":
    asyncio.run(main())
