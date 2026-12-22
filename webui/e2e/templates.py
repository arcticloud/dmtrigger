"""Run every flow template of the panel through the server's own validator, in both languages.

usage (from webui/): python e2e/templates.py
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

WEBUI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WEBUI.parent / "src"))
from dmtrigger.flow_spec import ValidationError, parse_spec  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    bundle = Path(tmp) / "templates.mjs"
    esbuild = WEBUI / "node_modules" / "esbuild" / "bin" / "esbuild"
    subprocess.run(["node", str(esbuild), str(WEBUI / "src/pages/flows/templates.ts"), "--format=esm", f"--outfile={bundle}",
                    "--log-level=error"], check=True)
    code = f"import({json.dumps(bundle.as_uri())}).then(m=>process.stdout.write(JSON.stringify({{en:m.templates('en'),ru:m.templates('ru')}})))"
    catalog = json.loads(subprocess.run(["node", "-e", code], check=True, capture_output=True).stdout.decode("utf-8"))

failed = False
for lang, items in catalog.items():
    for item in items:
        try:
            parse_spec({**item["spec"], "id": item["id"]})
            verdict = "ok"
        except ValidationError as exc:
            failed, verdict = True, f"INVALID {exc.errors}"
        print(f"{lang} {item['id']:10} {verdict}")
    assert len(items) >= 6
sys.exit(failed)
