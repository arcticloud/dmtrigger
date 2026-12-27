"""The names of screens, fields and buttons in the Meta review instructions are the ones the panel shows."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOC = (ROOT / "docs" / "app-review.md").read_text(encoding="utf-8")
TEMPLATE = DOC.split("### Instructions template", 1)[1].split("```")[1]
SCREENCASTS = re.findall(r"\*\*The screencast must show\*\*\n\n(.+?)(?=\n\n)", DOC, re.S)
ERASE = "Disconnect and delete all data"


def quoted(text):
    return {re.sub(r"\s+", " ", item) for item in re.findall(r'"([^"]+)"', text)}


def panel_strings():
    """Every whole string literal of the panel without Cyrillic; the English texts are among them."""
    found = set()
    for path in (ROOT / "webui" / "src").rglob("*"):
        if path.suffix in (".ts", ".tsx", ".json") and ".test." not in path.name:
            for _, text in re.findall(r"""(['"])((?:(?!\1)[^\\\n]|\\.)*)\1""", path.read_text(encoding="utf-8")):
                if not re.search("[а-яё]", text, re.I):
                    found.add(text.replace("\\'", "'"))
    return found


def test_the_instructions_name_the_main_steps():
    assert {"Sign in to your panel", "Access key", "Sign in", "Connect Instagram", "Write an answer", "Send",
            "Erase and connect another account", ERASE} <= quoted(TEMPLATE)
    assert "/?lang=en" in TEMPLATE and len(SCREENCASTS) == 3


@pytest.mark.parametrize("name", sorted(quoted(TEMPLATE + "".join(SCREENCASTS))))
def test_every_quoted_name_exists_in_the_panel(name):
    assert name in panel_strings()


def test_the_named_setting_exists():
    from dmtrigger.config import Limits
    assert "`reconcile_every_s`" in DOC and Limits().reconcile_every_s == 900 and Limits().reconcile_grace_s == 120
    assert "`reconcile_post_days`" in DOC and Limits().reconcile_post_days == 7
