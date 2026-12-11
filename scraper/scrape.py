"""Daily price snapshot for selected Xcite categories.

Usage:
  python scraper/scrape.py            # scrape categories in config.json
  python scraper/scrape.py discover   # print every category link found on the home page

Writes docs/data/products.json (all-time history) and, if nothing is found,
saves screenshots and captured network calls to debug/ so the selectors can be fixed.
"""
import asyncio
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urljoin, urlparse, urlencode, parse_qsl, urlunparse

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parent.parent
CONFIG = json.loads(Path(os.environ.get("CONFIG_PATH", ROOT / "config.json")).read_text(encoding="utf-8"))
DATA = Path(os.environ.get("DATA_DIR", ROOT / "docs" / "data"))
DEBUG = ROOT / "debug"
BASE = os.environ.get("XCITE_BASE", "https://www.xcite.com")
TODAY = os.environ.get("SNAPSHOT_DATE") or dt.datetime.utcnow().strftime("%Y-%m-%d")
CHROME = os.environ.get("CHROME_PATH")  # optional, for local testing

LOAD_MORE = re.compile(r"(load more|show more|view more|عرض المزيد|تحميل المزيد|المزيد)", re.I)

# Runs in the page: finds product links (…/p) and reads the prices on each card.
EXTRACT_JS = r"""
() => {
  const out = {};
  const priceRe = /([\d,]+\.\d{1,3})\s*(?:KD|K\.D|د\.ك)/gi;
  const links = [...document.querySelectorAll('a[href]')]
    .filter(a => { try { return /\/p\/?$/.test(new URL(a.href, location.href).pathname); } catch (e) { return false; } });
  for (const a of links) {
    const url = new URL(a.href, location.href);
    url.search = ''; url.hash = '';
    const key = url.href;
    // climb to the smallest ancestor that shows a price
    let card = a, hops = 0;
    while (card && hops < 8 && !priceRe.test(card.innerText || '')) { card = card.parentElement; hops++; priceRe.lastIndex = 0; }
    priceRe.lastIndex = 0;
    if (!card) continue;
    const text = card.innerText || '';
    const prices = [...text.matchAll(priceRe)].map(m => parseFloat(m[1].replace(/,/g, '')));
    if (!prices.length) continue;
    // struck-through element = old price, if the site marks it that way
    let was = null;
    const struck = card.querySelector('del, s, strike, [class*="old" i], [class*="was" i], [class*="strike" i], [class*="original" i]');
    if (struck) { const m = (struck.innerText || '').match(/([\d,]+\.\d{1,3})/); if (m) was = parseFloat(m[1].replace(/,/g, '')); }
    let price;
    if (was !== null) { price = prices.find(p => p !== was) ?? prices[0]; }
    else { price = Math.min(...prices); if (prices.length > 1 && Math.max(...prices) > price) was = Math.max(...prices); }
    // badges ("Best Seller", "B1G1 …") are images too, so take the longest text candidate
    const imgs = [...card.querySelectorAll('img')];
    const cands = [...imgs.map(i => i.alt || ''), a.getAttribute('title') || '',
                   ...[...card.querySelectorAll('a[href]')].map(x => (x.innerText || '').trim().split('\n')[0])]
                  .map(t => t.trim()).filter(t => t && !/KD/.test(t));
    const name = cands.sort((x, y) => y.length - x.length)[0] || '';
    const img = imgs.find(i => (i.alt || '').trim() === name) || imgs.sort((x, y) => (y.naturalWidth || 0) - (x.naturalWidth || 0))[0];
    if (!out[key] || (out[key].name || '').length < (name || '').length) {
      out[key] = { url: key, name, price, was, img: img ? (img.currentSrc || img.src) : null,
                   out_of_stock: /out of stock|غير متوفر|نفذ/i.test(text) };
    }
  }
  return Object.values(out);
}
"""


def product_id(url: str) -> str:
    path = urlparse(url).path.rstrip("/")
    if path.endswith("/p"):
        path = path[:-2]
    return path.rsplit("/", 1)[-1] or path


def with_page(url: str, n: int) -> str:
    u = urlparse(url)
    q = dict(parse_qsl(u.query))
    q["page"] = str(n)
    return urlunparse(u._replace(query=urlencode(q)))


async def settle(page):
    try:
        await page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass


async def scroll_and_expand(page, delay):
    """Scroll to the bottom and press 'load more' until the product count stops growing."""
    last, stalls = -1, 0
    for _ in range(CONFIG.get("max_pages", 60) * 2):
        items = await page.evaluate(EXTRACT_JS)
        if len(items) == last:
            stalls += 1
            if stalls >= 2:  # two rounds with nothing new = end of list
                break
        else:
            stalls = 0
        last = len(items)
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await page.wait_for_timeout(int(delay * 1000))
        btn = page.get_by_role("button", name=LOAD_MORE)
        if await btn.count():
            try:
                await btn.first.click(timeout=3000)
                await settle(page)
                await page.wait_for_timeout(int(delay * 1000))
            except Exception:
                pass
    return await page.evaluate(EXTRACT_JS)


async def scrape_category(ctx, cat, delay, captured):
    page = await ctx.new_page()

    async def on_response(resp):
        ct = resp.headers.get("content-type", "")
        if "json" in ct and len(captured) < 200:
            captured.append({"category": cat["name"], "url": resp.url, "status": resp.status})

    page.on("response", on_response)
    found = {}
    await page.goto(cat["url"], wait_until="domcontentloaded", timeout=60000)
    await settle(page)
    for item in await scroll_and_expand(page, delay):
        found[item["url"]] = item

    # Numbered pages as a fallback (…?page=2, 3, …) until nothing new appears.
    for n in range(2, CONFIG.get("max_pages", 60) + 1):
        before = len(found)
        await page.goto(with_page(cat["url"], n), wait_until="domcontentloaded", timeout=60000)
        await settle(page)
        for item in await scroll_and_expand(page, delay):
            found.setdefault(item["url"], item)
        if len(found) == before:
            break
        await page.wait_for_timeout(int(delay * 1000))

    if not found:
        DEBUG.mkdir(exist_ok=True)
        safe = re.sub(r"\W+", "_", cat["url"])[-60:]
        await page.screenshot(path=str(DEBUG / f"{safe}.png"), full_page=True)
        (DEBUG / f"{safe}.html").write_text(await page.content(), encoding="utf-8")
    await page.close()
    for item in found.values():
        item["category"] = cat["name"]
    return list(found.values())


async def discover(ctx):
    page = await ctx.new_page()
    await page.goto(BASE, wait_until="domcontentloaded", timeout=60000)
    await settle(page)
    links = await page.evaluate(
        "() => [...new Set([...document.querySelectorAll('a[href]')].map(a => a.href).filter(h => /\\/c\\/?(\\?|$)/.test(h)))]"
    )
    for l in sorted(links):
        print(l)


def merge(items):
    """Append today's prices to docs/data/products.json. Only changes are stored."""
    DATA.mkdir(parents=True, exist_ok=True)
    path = DATA / "products.json"
    db = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"updated": None, "products": {}}
    seen = set()
    for it in items:
        pid = product_id(it["url"])
        seen.add(pid)
        p = db["products"].setdefault(pid, {"name": it["name"], "url": it["url"], "category": it["category"],
                                            "img": it.get("img"), "first_seen": TODAY, "history": []})
        p.update({"name": it["name"] or p["name"], "url": it["url"], "category": it["category"],
                  "img": it.get("img") or p.get("img"), "last_seen": TODAY, "in_stock": not it.get("out_of_stock")})
        point = [TODAY, it["price"], it.get("was")]
        h = p["history"]
        if h and h[-1][0] == TODAY:
            h[-1] = point
        elif not h or h[-1][1:3] != point[1:3]:
            h.append(point)
    db["updated"] = TODAY
    db["count_today"] = len(seen)
    path.write_text(json.dumps(db, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return len(seen)


async def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "scrape"
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True, executable_path=CHROME or None)
        ctx = await browser.new_context(
            locale="en-US",
            viewport={"width": 1366, "height": 900},
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
        )
        if mode == "discover":
            await discover(ctx)
            return
        captured, items = [], []
        for cat in CONFIG["categories"]:
            try:
                got = await scrape_category(ctx, cat, CONFIG.get("delay_seconds", 2), captured)
            except Exception as e:  # keep going with the other categories
                print(f"!! {cat['name']}: {e}")
                got = []
            print(f"{cat['name']}: {len(got)} products")
            items += got
        await browser.close()

    if not items:
        DEBUG.mkdir(exist_ok=True)
        (DEBUG / "network.json").write_text(json.dumps(captured, indent=1), encoding="utf-8")
        print("No products found. See the debug/ folder (screenshots, HTML, JSON calls).")
        sys.exit(1)
    n = merge(items)
    print(f"Saved {n} products for {TODAY}")


if __name__ == "__main__":
    asyncio.run(main())
