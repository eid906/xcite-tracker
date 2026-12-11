"""Diagnostics: render product pages and report what a shopper sees about stock."""
import asyncio, json, re, sys
from playwright.async_api import async_playwright
URLS = json.loads(sys.argv[1])
async def main():
    async with async_playwright() as pw:
        b = await pw.chromium.launch()
        pg = await b.new_page(viewport={"width": 1366, "height": 900})
        for u in URLS:
            try:
                await pg.goto(u, wait_until="networkidle", timeout=60000); await pg.wait_for_timeout(1500)
                t = await pg.evaluate("() => document.body.innerText")
                vis = re.findall(r"(out of stock[^\n]{0,30}|in stock[^\n]{0,20}|notify me|add to cart)", t, re.I)
                btn = await pg.evaluate("() => [...document.querySelectorAll('button')].filter(x => /add to cart/i.test(x.innerText)).map(x => x.disabled)")
                print(f"{u.split('/')[-2][:55]} | visible={sorted(set(v.strip().lower() for v in vis))[:4]} | add-to-cart disabled={btn[:2]}")
            except Exception as e:
                print(u, "ERR", e)
        await b.close()
asyncio.run(main())
