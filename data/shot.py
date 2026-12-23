import asyncio, sys
from playwright.async_api import async_playwright

async def main():
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:3000/"
    out = sys.argv[2] if len(sys.argv) > 2 else "data/shot.png"
    async with async_playwright() as p:
        b = await p.chromium.launch()
        page = await b.new_page(viewport={"width": 1440, "height": 900})
        errs = []
        page.on("console", lambda m: errs.append(f"{m.type}: {m.text}") if m.type == "error" else None)
        page.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
        await page.goto(url, wait_until="networkidle", timeout=60000)
        await page.wait_for_timeout(1500)
        await page.screenshot(path=out, full_page=False)
        print("TITLE:", await page.title())
        print("TEXT_SAMPLE:", (await page.inner_text("body"))[:400].replace("\n", " | "))
        print("CONSOLE_ERRORS:", errs[:8] if errs else "none")
        await b.close()

asyncio.run(main())
