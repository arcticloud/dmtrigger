"""Code-word spec: validation against the strict rules and rendering."""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, fields
from urllib.parse import urlsplit

from .matching import expand_aliases, normalize

TEMPLATE_TEXT_MAX = 640      # Instagram button-template text
BUTTON_MAX = 20
COMMENT_REPLY_MAX = 300
GREETINGS = 20
NAME = "{name}"
PROFILES = {"strict": "strict", "classic": "strict", "relaxed": "relaxed", "default": "relaxed"}
_KEY = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
_URLISH = re.compile(r"(https?://|www\.|\b[\w-]+\.[a-z]{2,24}(/|\b))", re.I)
_BRACES = re.compile(r"[{}]")
_HANDLE = re.compile(r"(?<![\w.])@[A-Za-z0-9_.]+")


class SpecError(ValueError):
    pass


def emoji_count(s: str) -> int:
    return sum(1 for ch in s if ord(ch) >= 0x1F000 or 0x2600 <= ord(ch) <= 0x27BF)


@dataclass(frozen=True)
class Button:
    title: str
    url: str


@dataclass(frozen=True)
class WordSpec:
    key: str
    aliases: tuple[str, ...]
    greetings: tuple[str, ...]
    greeting_button: str
    not_subscribed: str
    recheck_button: str
    material: str
    material_buttons: tuple[Button, ...]
    comment_replies: tuple[str, ...]
    media_ids: tuple[str, ...] = ()
    profile: str = "strict"

    def to_json(self) -> dict:
        d = asdict(self)
        d["aliases"] = list(self.aliases)
        d["greetings"] = list(self.greetings)
        d["comment_replies"] = list(self.comment_replies)
        d["media_ids"] = list(self.media_ids)
        d["material_buttons"] = [asdict(b) for b in self.material_buttons]
        if self.profile == "strict":
            d.pop("profile", None)       # keep strict serialization unchanged
        return d

    def all_texts(self) -> list[str]:
        """Texts that must be unique across the words of one account."""
        return [*self.greetings, self.not_subscribed, self.material, *self.comment_replies]


KEYS = tuple(f.name for f in fields(WordSpec))      # everything parse_spec reads


def _text(label: str, s: object, limit: int, *, allow_name: bool = False, allow_url: bool = False,
          max_emoji: int | None = 1) -> str:
    if not isinstance(s, str) or not s.strip():
        raise SpecError(f"{label}: empty")
    s = s.strip()
    probe = s.replace(NAME, "@" + "x" * 30) if allow_name else s   # 30-char handle, maybe rendered as @handle
    if len(probe) > limit:
        raise SpecError(f"{label}: {len(probe)} chars > {limit}")
    if _BRACES.search(s.replace(NAME, "") if allow_name else s):
        raise SpecError(f"{label}: only the {NAME} placeholder is allowed")
    if not allow_url and _URLISH.search(_HANDLE.sub(" ", s)):   # @studio.ai is a handle, not a link
        raise SpecError(f"{label}: links are not allowed here")
    if max_emoji is not None and emoji_count(s) > max_emoji:
        raise SpecError(f"{label}: more than one emoji")
    return s


def _button(label: str, s: object) -> str:
    if not isinstance(s, str) or not s.strip():
        raise SpecError(f"{label}: empty")
    s = s.strip()
    if len(s) > BUTTON_MAX:
        raise SpecError(f"{label}: {len(s)} chars > {BUTTON_MAX}")
    if s.endswith("."):
        raise SpecError(f"{label}: no trailing period")
    if emoji_count(s):
        raise SpecError(f"{label}: no emoji on buttons")
    return s


def _url(label: str, s: object) -> str:
    if not isinstance(s, str):
        raise SpecError(f"{label}: not a string")
    p = urlsplit(s.strip())
    if p.scheme != "https" or not p.netloc or any(c.isspace() for c in s.strip()):
        raise SpecError(f"{label}: only https:// links")
    return s.strip()


def _distinct(label: str, items: list[str]) -> None:
    seen = set()
    for t in items:
        n = normalize(t)
        if n in seen:
            raise SpecError(f"{label}: duplicate text {t[:40]!r}")
        seen.add(n)


def _resolve_profile(value: object) -> str:
    if not isinstance(value, str):
        raise SpecError(f"profile: unknown profile {value!r}")
    profile = PROFILES.get(value.strip().lower())
    if profile is None:
        raise SpecError(f"profile: unknown profile {value!r}")
    return profile


def parse_spec(raw: dict, *, profile: str | None = None, stored: bool = False) -> WordSpec:
    """`stored`: the spec comes from the database, not from somebody who writes it now."""
    selected = profile if profile is not None else raw.get("profile", "strict")
    selected_profile = _resolve_profile(selected)
    strict = selected_profile == "strict"
    max_emoji = 1 if strict else None
    key = str(raw.get("key", ""))
    # earlier versions used match(), which lets a key end with one newline: such a stored word still has to answer
    if not (_KEY.match if stored else _KEY.fullmatch)(key):
        raise SpecError("key: latin lowercase, digits, dash, 2-32 chars")
    aliases = raw.get("aliases") or []
    if not isinstance(aliases, list) or not 1 <= len(aliases) <= 50 or not all(isinstance(a, str) for a in aliases):
        raise SpecError("aliases: 1-50 strings")
    aliases = [a.strip() for a in aliases]      # checked as stored: normalize() cuts long text, padding would shift the cut
    if not expand_aliases(aliases):
        raise SpecError("aliases: nothing left after normalization")

    greetings = raw.get("greetings") or []
    if strict:
        if not isinstance(greetings, list) or len(greetings) != GREETINGS:
            raise SpecError(f"greetings: exactly {GREETINGS} variants (anti-spam rule)")
    elif not isinstance(greetings, list) or not 1 <= len(greetings) <= GREETINGS:
        raise SpecError(f"greetings: 1-{GREETINGS} variants")
    greetings = [_text(f"greetings[{i}]", g, TEMPLATE_TEXT_MAX, allow_name=True, max_emoji=max_emoji)
                 for i, g in enumerate(greetings)]
    _distinct("greetings", greetings)

    replies = raw.get("comment_replies") or []
    if strict:
        if not isinstance(replies, list) or not 10 <= len(replies) <= 15:
            raise SpecError("comment_replies: 10-15 variants")
    elif not isinstance(replies, list) or not 0 <= len(replies) <= 15:
        raise SpecError("comment_replies: 0-15 variants")
    replies = [_text(f"comment_replies[{i}]", r, COMMENT_REPLY_MAX, max_emoji=max_emoji)
               for i, r in enumerate(replies)]
    _distinct("comment_replies", replies)
    if strict:
        primary = normalize(aliases[0])
        for i, r in enumerate(replies):
            if (" " + primary + " ") not in (" " + normalize(r) + " "):
                raise SpecError(f"comment_replies[{i}]: must tell to write {aliases[0]!r} in DM as the fallback")

    buttons = raw.get("material_buttons") or []
    if not isinstance(buttons, list) or not 1 <= len(buttons) <= 3:
        raise SpecError("material_buttons: 1-3 buttons")
    mbuttons = tuple(Button(_button(f"material_buttons[{i}].title", b.get("title")),
                            _url(f"material_buttons[{i}].url", b.get("url")))
                     for i, b in enumerate(buttons) if isinstance(b, dict))
    if len(mbuttons) != len(buttons):
        raise SpecError("material_buttons: each is {title, url}")

    media = raw.get("media_ids") or []
    if not isinstance(media, list) or not all(isinstance(m, str) and m.isdigit() for m in media):
        raise SpecError("media_ids: list of numeric strings")

    spec = WordSpec(
        key=key,
        aliases=tuple(aliases),
        greetings=tuple(greetings),
        greeting_button=_button("greeting_button", raw.get("greeting_button")),
        not_subscribed=_text("not_subscribed", raw.get("not_subscribed"), TEMPLATE_TEXT_MAX, max_emoji=max_emoji),
        recheck_button=_button("recheck_button", raw.get("recheck_button")),
        material=_text("material", raw.get("material"), TEMPLATE_TEXT_MAX, allow_url=True, max_emoji=max_emoji),
        material_buttons=mbuttons,
        comment_replies=tuple(replies),
        media_ids=tuple(media),
        profile=selected_profile,
    )
    _distinct("texts", spec.all_texts())
    return spec


def spec_from_json(d: dict) -> WordSpec:
    return parse_spec(d, stored=True)


def render_greeting(template: str, username: str | None, first_name: str | None = None) -> str:
    """Insert the username, or the first name where a channel has no usernames (Messenger, WhatsApp).

    Without a name drop the placeholder and the comma before it.
    """
    if not username and first_name and not _URLISH.search(first_name):
        return template.replace(NAME, first_name)
    if username:
        # a dotted handle like "site.com" reads as a link; as a mention it does not
        name = "@" + username if _URLISH.search(username) else username
        return template.replace(NAME, name)
    out = template.replace(", " + NAME, "").replace(" " + NAME, "").replace(NAME, "")
    return out.strip()


def press_delay_s(greeting_idx: int) -> int:
    """5/10/15 s after the button press, spread by greeting variant."""
    return 5 if greeting_idx < 7 else 10 if greeting_idx < 14 else 15
