"""Checks stock on the product page for products that changed price today or are shown as discounted.
A price recorded while the product is out of stock is marked with "x" so the analysis ignores it.

  python scraper/stock.py           # normal daily run
  python scraper/stock.py test 5    # print results for 5 products, change nothing
"""
import asyncio
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

import aiohttp

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("DATA_DIR", ROOT / "docs" / "data"))
TODAY = os.environ.get("SNAPSHOT_DATE") or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
CONCURRENCY = 4
TEST = len(sys.argv) > 1 and sys.argv[1] == "test"
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
      "Accept-Language": "en-US,en;q=0.9"}
AVAIL = re.compile(r'itemprop="availability"\s+content="[^"]*/(\w+)"', re.I)
PRICE = re.compile(r'itemprop="price"\s+content="([\d.]+)"', re.I)
OOS = {"outofstock", "soldout", "discontinued"}
# the visible label (an element, not the translations JSON, which has the same words after a colon)
OOS_LABEL = re.compile(r'>\s*(Out of stock online|Out Of Stock|Out of stock|Discontinued|pdp_product_outofstock_label|pdp_product_discontinued_label)\s*<')


async def check(session, sem, url):
    async with sem:
        for i in range(3):
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=45)) as r:
                    if r.status in (429, 503):
                        await asyncio.sleep(10 * (i + 1))
                        continue
                    html = await r.text(errors="ignore")
                    a, p, lab = AVAIL.search(html), PRICE.search(html), OOS_LABEL.search(html)
                    avail = a.group(1) if a else None
                    if lab:
                        avail = "OutOfStock"
                    if TEST and "macbook-air-m3" in url:
                        for m in list(re.finditer(r"out of stock", html, re.I))[:6]:
                            print("   MAC CTX:", re.sub(r"\s+", " ", html[max(0, m.start() - 120): m.start() + 60]))
                    await asyncio.sleep(0.7)
                    return url, r.status, (avail if p or a else None), (float(p.group(1)) if p else None)
            except Exception:
                await asyncio.sleep(5 * (i + 1))
        return url, None, None, None


async def main():
    test = len(sys.argv) > 1 and sys.argv[1] == "test"
    db = json.loads((DATA / "products.json").read_text(encoding="utf-8"))
    P = db["products"]
    targets = [p for p in P.values()
               if p.get("last_seen") == TODAY and (p["history"][-1][0] == TODAY or (p["history"][-1][2] or 0) > p["history"][-1][1])]
    if test:
        n = int(sys.argv[2]) if len(sys.argv) > 2 else 5
        mac = [p for p in P.values() if "macbook-air-m3-8gb-ram-256gb-ssd-15-3-inch-2024-starlight" in p["url"]]
        disc = [p for p in P.values() if (p["history"][-1][2] or 0) > p["history"][-1][1]]
        targets = mac + targets[:n] + disc[:n]
    print(f"Checking stock for {len(targets)} products")
    sem = asyncio.Semaphore(CONCURRENCY)
    by_url = {p["url"]: p for p in targets}
    oos = unknown = 0
    async with aiohttp.ClientSession(headers=UA) as s:
        for fut in asyncio.as_completed([check(s, sem, p["url"]) for p in targets]):
            url, status, avail, price = await fut
            p = by_url[url]
            if test:
                print(f"{p['name'][:50]} | http={status} | availability={avail} | page price={price} | listing price={p['history'][-1][1]}")
                continue
            if avail is None:
                unknown += 1
                continue
            in_stock = avail.lower() not in OOS
            p["in_stock"], p["stock_checked"] = in_stock, TODAY
            last = p["history"][-1]
            if not in_stock:
                oos += 1
                if last[0] == TODAY and len(last) == 3:
                    last.append("x")  # price recorded while out of stock
    if not test:
        (DATA / "products.json").write_text(json.dumps(db, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        print(f"{oos} out of stock, {unknown} could not be read")


if __name__ == "__main__":
    asyncio.run(main())
