"""Take the pictures of the README from `dmtrigger demo`, in English and in Russian.

    pip install playwright && playwright install chromium
    npm --prefix webui run build
    python tools/readme_shots.py OUTDIR
"""
from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
WORDS = {"en": ("Test", "My reels", "New flow", ""), "ru": ("Проверить", "Мои рилсы", "Новый сценарий", "-ru")}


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
            page.on("console", lambda m: problems.append(m.text) if m.type == "error" else None)
            page.goto(link)
            page.wait_for_timeout(800)

            def shot(name: str) -> None:
                page.wait_for_timeout(1200)
                page.screenshot(path=str(out / f"{name}{suffix}.png"))

            page.goto(f"{base}/#/inbox")
            page.wait_for_timeout(1000)
            page.locator("a[href*='#/inbox/']").first.click()
            shot("inbox")
            page.set_viewport_size({"width": 1440, "height": 780})
            page.goto(f"{base}/#/flows")
            page.wait_for_timeout(1000)
            page.locator("a[href*='#/flows/']").first.click()
            page.locator(".step").first.wait_for()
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
            page.goto(f"{base}/#/analytics")
            page.reload()
            shot("analytics")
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
