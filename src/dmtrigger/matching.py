"""Keyword matching: literal whole words after normalization, plus one-letter typos of words >= 6 letters in short
comments. `find_home` is the generous under-the-reel rule: 2-3 typos, split words, extra letters. No regex from
user input, no LLM."""
from __future__ import annotations

import unicodedata

_RU = "йцукенгшщзхъфывапролджэячсмитьбю"
_EN = "qwertyuiop[]asdfghjkl;'zxcvbnm,."
RU_TO_EN = str.maketrans(_RU, _EN)
EN_TO_RU = str.maketrans(_EN, _RU)
# Ukrainian keyboard layout on the same physical keys as QWERTY.
_UK = "йцукенгшщзхїфівапролджєячсмитьбю"
UK_TO_EN = str.maketrans(_UK + "ґ", _EN + "\\")  # ґ sits on the backslash key
EN_TO_UK = str.maketrans(_EN, _UK)
_RU_ONLY = frozenset(_RU) - frozenset(_UK)

MAX_TEXT = 4096  # the longest message of any channel (Telegram, WhatsApp); longer input is cut before matching
FUZZY_MIN = 6  # typo matching only for aliases of at least this many letters
FUZZY_MAX_TOKENS = 4  # typo matching only in comments of at most this many words


def normalize(text: str) -> str:
    """NFC, lowercase, ё->е, everything that is not a letter/digit becomes a space, spaces collapsed."""
    text = unicodedata.normalize("NFC", text[:MAX_TEXT]).lower().replace("ё", "е")
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        out.append(ch if cat[0] in ("L", "N") or cat == "Mn" else " ")
    return " ".join("".join(out).split())


def layout_variants(alias: str) -> set[str]:
    """The alias typed with the wrong keyboard layout (банан -> ,fyfy ; prompt -> зкщьзе)."""
    low = alias.lower().replace("ё", "е")
    tables = [RU_TO_EN, EN_TO_RU, EN_TO_UK]
    if not _RU_ONLY & set(low):  # these letters are not on the Ukrainian layout and would stay in the middle of the word
        tables.append(UK_TO_EN)
    return {low.translate(table) for table in tables} - {low}


def expand_aliases(aliases: list[str]) -> set[str]:
    """Normalized aliases plus their wrong-layout twins. Empty results are dropped."""
    out: set[str] = set()
    for a in aliases:
        for v in {a, *layout_variants(a)}:
            n = normalize(v)
            if n and len(n.replace(" ", "")) >= 2:
                out.add(n)
    return out


def _within_one(a: str, b: str) -> bool:
    """True if the Damerau-Levenshtein distance between a and b is <= 1:
    one insert, delete, substitute, or swap of two adjacent letters. Equal strings -> True."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diffs = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diffs) == 1:
            return True                                   # one substitution
        return (len(diffs) == 2 and diffs[1] == diffs[0] + 1
                and a[diffs[0]] == b[diffs[1]] and a[diffs[1]] == b[diffs[0]])   # adjacent swap
    long_, short = (a, b) if len(a) > len(b) else (b, a)  # exactly one insert/delete
    i = j = 0
    skipped = False
    while j < len(short):
        if long_[i] == short[j]:
            i += 1
            j += 1
        elif skipped:
            return False
        else:
            skipped = True
            i += 1
    return True


def find(text: str, aliases: dict[str, int]) -> tuple[int, str] | None:
    """Return (word_id, alias) of the earliest whole-word hit; on a tie the longer alias wins.

    Without an exact hit, one-letter typos of long aliases still match in short comments:
    a single unambiguous word_id wins, zero or two+ candidate word_ids -> None."""
    norm = normalize(text)
    hay = " " + norm + " "
    best: tuple[int, int, str, int] | None = None   # (pos, -len, alias, word_id)
    for alias, word_id in aliases.items():
        pos = hay.find(" " + alias + " ")
        if pos < 0:
            continue
        cand = (pos, -len(alias), alias, word_id)
        if best is None or cand < best:
            best = cand
    if best:
        return (best[3], best[2])
    tokens = norm.split()
    if len(tokens) > FUZZY_MAX_TOKENS:
        return None
    candidates = [(alias, word_id) for alias, word_id in aliases.items()
                  if " " not in alias and len(alias) >= FUZZY_MIN]
    matched: dict[int, set[str]] = {}
    for token in tokens:
        if len(token) < FUZZY_MIN - 1:
            continue
        for alias, word_id in candidates:
            if _within_one(token, alias):
                matched.setdefault(word_id, set()).add(alias)
    if len(matched) == 1:
        word_id, hits = next(iter(matched.items()))
        return (word_id, sorted(hits)[0])
    return None


def distance(a: str, b: str, cap: int) -> int:
    """Optimal-string-alignment Damerau-Levenshtein distance (insert, delete, substitute, adjacent swap).
    Returns cap + 1 as soon as a whole DP row exceeds cap: callers only compare against a small threshold."""
    if a == b:
        return 0
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev2: list[int] | None = None          # row i-2, for the adjacent swap
    prev = list(range(len(b) + 1))          # row 0
    for i in range(1, len(a) + 1):
        cur = [i] + [0] * len(b)
        ca = a[i - 1]
        row_min = i
        for j in range(1, len(b) + 1):
            v = min(prev[j] + 1,                            # delete a[i]
                    cur[j - 1] + 1,                         # insert b[j]
                    prev[j - 1] + (0 if ca == b[j - 1] else 1))    # substitute / copy
            if i > 1 and j > 1 and ca == b[j - 2] and a[i - 2] == b[j - 1]:
                v = min(v, prev2[j - 2] + 1)                # adjacent swap
            cur[j] = v
            row_min = min(row_min, v)
        if row_min > cap:
            return cap + 1
        prev2, prev = prev, cur
    return prev[len(b)] if prev[len(b)] <= cap else cap + 1


def allowed_typos(alias: str) -> int:
    """How many edits a viewer may still make under the reel that advertises this alias."""
    n = len(alias.replace(" ", ""))
    return 0 if n <= 2 else 1 if n <= 5 else 2 if n <= 8 else 3


HOME_MAX_TOKENS = 8  # the generous rule never applies to long comments


def find_home(text: str, aliases: dict[str, int]) -> tuple[int, str] | None:
    """Generous matching for comments under the reel that advertises exactly one word: every alias in
    `aliases` belongs to the same word_id, so a hit can not steal another word's flow.

    2-3 typos, a word split in two ("bak tool"), or a few extra letters ("baktoolpls") still count.
    Everywhere else `find` stays strict, so the bot does not answer random comments."""
    tokens = normalize(text).split()
    if not tokens or len(tokens) > HOME_MAX_TOKENS:
        return None
    pieces = tokens + [tokens[i] + tokens[i + 1] for i in range(len(tokens) - 1)]
    for alias, word_id in aliases.items():
        alias_ns = alias.replace(" ", "")
        allowed = allowed_typos(alias_ns)
        short = len(alias_ns) <= 4
        for piece in pieces:
            if len(piece) < 3:
                continue
            d = distance(piece, alias_ns, allowed)
            if d <= allowed:
                if d and short and len(tokens) > 2:
                    continue    # a 3-4 letter word with a typo is a coincidence in a longer comment
                return (word_id, alias)
            if len(alias_ns) >= 4 and alias_ns in piece and len(piece) <= len(alias_ns) + 6:
                return (word_id, alias)      # "baktoolpls", "thebaktool"
    return None
