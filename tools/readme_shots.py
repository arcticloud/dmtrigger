"""Take the pictures of the README from `dmtrigger demo`, in English and in Russian.

    pip install playwright && playwright install chromium
    npm --prefix webui run build
    python tools/readme_shots.py OUTDIR
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from playwright.sync_api import Page, Route, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
# A busy machine draws the board and its photos late, and a fixed pause then takes an empty picture.
LOADED = """() => [...document.images].every((i) => {
    const box = i.getBoundingClientRect()
    const seen = box.width && box.bottom > 0 && box.right > 0 && box.top < innerHeight && box.left < innerWidth
    return !seen || (i.complete && i.naturalWidth > 0)
})"""
WORDS = {"en": ("Test", "My reels", "New flow", ""), "ru": ("Проверить", "Мои рилсы", "Новый сценарий", "-ru")}


def profile(page: Page, base: str) -> None:
    """The page in front of several accounts. The demo has one account, so the answers of the profile are made up here."""
    me = {"email": "anna@example.com", "wanted": [], "accounts": [
        {"name": "@clay.studio", "url": f"{base}/studio", "role": "owner"},
        {"name": "@clay.kids", "url": f"{base}/kids", "role": "editor"},
        {"name": "@clay.shop", "url": f"{base}/shop", "role": "viewer"}]}

    def answer(route: Route) -> None:
        data = me if route.request.url.endswith("/me") else {"photo": None}
        route.fulfill(content_type="application/json", body=json.dumps({"ok": True, "data": data}))

    html = (ROOT / "webui/dist/profile.html").read_text(encoding="utf-8")
    page.route("**/api/profile/**", answer)
    page.route("**/profile", lambda route: route.fulfill(content_type="text/html", body=html))
    page.goto(f"{base}/profile")


def shoot(out: Path, lang: str) -> list[str]:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
    demo = subprocess.Popen([sys.executable, "-m", "dmtrigger.cli", "demo", "--port", str(port), "--lang", lang, "--static", str(ROOT / "webui" / "dist")],
                            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    problems: list[str] = []
    try:
        assert demo.stdout
        link = next(m.group(1) for line in demo.stdout if (m := re.search(r"(http://\S+/#token=\S+)", line)))
        base = link.split("/#")[0]
        test, reels, new, suffix = WORDS[lang]
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2,
                                       locale="ru-RU" if lang == "ru" else "en-US").new_page()
            page.on("pageerror", lambda e: problems.append(str(e)))
            # A tag the demo already has answers 409, and that is fine here.
            page.on("console", lambda m: problems.append(m.text) if m.type == "error" and "409" not in m.text else None)
            page.goto(link)
            page.wait_for_timeout(800)

            def shot(name: str) -> None:
                page.wait_for_timeout(1200)
                page.wait_for_function(LOADED)
                page.wait_for_timeout(300)
                page.screenshot(path=str(out / f"{name}{suffix}.png"))

            page.goto(f"{base}/#/inbox")
            page.wait_for_timeout(1000)
            page.locator("a[href*='#/inbox/']").first.click()
            shot("inbox")
            page.set_viewport_size({"width": 1440, "height": 780})
            page.goto(f"{base}/#/flows")
            page.wait_for_timeout(1000)
            page.locator("a[href='#/flows/audit']").first.click()
            page.locator(".canvas[data-ready]").wait_for()
            shot("builder")
            page.get_by_role("button", name=test, exact=True).click()
            page.set_viewport_size({"width": 1440, "height": 900})
            page.wait_for_timeout(1500)
            page.get_by_role("button", name=reels, exact=True).last.click()
            shot("test-phone")
            page.goto(f"{base}/#/flows")
            page.wait_for_timeout(900)
            page.get_by_role("button", name=new, exact=True).first.click()
            page.locator('[data-template="guide"]').wait_for()
            shot("gallery")
            page.locator('[data-template="quiz"]').click()
            shot("setup")
            page.set_viewport_size({"width": 1230, "height": 520})
            page.evaluate("""async ({lang, word, link, token}) => {
                const call = (path, body) => fetch('/api/v1/' + path, {method: 'POST', headers: {authorization: 'Bearer ' + token, 'content-type': 'application/json'}, body: JSON.stringify(body)}).then((r) => r.json())
                const made = (await call('flow-templates/guide', {lang, id: 'spring-guide', params: {word, link}})).data
                for (const tag of made.tags) await call('tags', tag)
                for (const field of made.fields) await call('fields', field)
                await call('flows', made.spec)
            }""", {"lang": lang, "word": "весна" if lang == "ru" else "spring", "link": "https://example.com/spring", "token": link.split("#token=")[1]})
            page.goto(f"{base}/#/flows/spring-guide")
            page.locator(".canvas[data-ready]").wait_for()
            page.evaluate("document.querySelector('.toolbar').style.visibility = 'hidden'")
            page.wait_for_timeout(900)
            page.locator(".canvas").screenshot(path=str(out / f"agent{suffix}.png"))
            page.set_viewport_size({"width": 1440, "height": 900})
            page.goto(f"{base}/#/analytics")
            page.reload()
            shot("analytics")
            page.goto(f"{base}/#/words")
            page.locator("a[href$='/review']").first.wait_for()
            shot("words")
            page.locator("a[href$='/review']").first.click()
            page.wait_for_url("**/review")
            shot("word-review")
            page.set_viewport_size({"width": 700, "height": 560})
            profile(page, base)
            page.get_by_text("@clay.kids").wait_for()
            shot("profile")
            browser.close()
    finally:
        demo.terminate()
        demo.wait(timeout=20)
    return problems


def main() -> int:
    out = Path(sys.argv[1]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor() as pool:
        found = [x for r in pool.map(lambda lang: shoot(out, lang), WORDS) for x in r]
    print("console errors:", found)
    return bool(found)


if __name__ == "__main__":
    raise SystemExit(main())
