"""One-off diagnostics: live card text for a product, and stock markup in archived pages."""
import asyncio, re, sys
import aiohttp
from playwright.async_api import async_playwright

ARCHIVED = [
    ("20250121", "https://www.xcite.com/samsung-galaxy-s23-ultra-256gb-phone-phantom-black/p"),  # suspected out of stock
    ("20250123", "https://www.xcite.com/samsung-galaxy-s23-ultra-256gb-phone-phantom-black/p"),  # 2 days later, 209.9
    ("20260416", "https://www.xcite.com/apple-iphone-17-pro-6-3-256gb-deep-blue/p"),           # in stock
]
LIVE_LIST = "https://www.xcite.com/laptops/c"
LIVE_MATCH = "macbook-air-m3-8gb-ram-256gb-ssd-15-3-inch-2024-starlight"

async def archived():
    async with aiohttp.ClientSession(headers={"User-Agent": "xcite-price-history-research/1.0"}) as s:
        for ts, url in ARCHIVED:
            async with s.get(f"https://web.archive.org/web/{ts}id_/{url}", timeout=aiohttp.ClientTimeout(total=120)) as r:
                html = await r.text(errors="ignore")
            print(f"\n### {ts} {url} status={r.status} final={r.url} len={len(html)}")
            for m in list(re.finditer(r'availability|OutOfStock|InStock|out of stock|out-of-stock|notify me|sold out|add to cart', html, re.I))[:12]:
                print("  CTX:", re.sub(r"\s+", " ", html[max(0, m.start() - 100): m.start() + 140]))
            for m in list(re.finditer(r'itemprop="price"', html, re.I))[:2]:
                print("  PRICE:", re.sub(r"\s+", " ", html[max(0, m.start() - 60): m.start() + 120]))

async def live():
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        pg = await b.new_page(viewport={"width": 1366, "height": 900})
        await pg.goto(LIVE_LIST, wait_until="networkidle", timeout=90000)
        for _ in range(15):
            n = await pg.evaluate(f"() => document.querySelectorAll('a[href*=\"{LIVE_MATCH}\"]').length")
            if n: break
            await pg.evaluate("window.scrollTo(0, document.body.scrollHeight)"); await pg.wait_for_timeout(1500)
        txt = await pg.evaluate(f"""() => {{
            const a = document.querySelector('a[href*="{LIVE_MATCH}"]'); if (!a) return 'NOT FOUND';
            let c = a; for (let i = 0; i < 8 && c && !/KD/.test(c.innerText || ''); i++) c = c.parentElement;
            return (c ? c.innerText : '') + '\\n--- HTML ---\\n' + (c ? c.outerHTML.slice(0, 2500) : '');
        }}""")
        print("\n### LIVE CARD\n", txt)
        await b.close()

asyncio.run(archived()); asyncio.run(live())
