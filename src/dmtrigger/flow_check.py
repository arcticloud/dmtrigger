"""Advice about a valid flow: what makes Instagram drop the answers or leaves people without one.

The validator in `flow_spec` refuses documents that cannot run. These rules are softer. They come from running code
words on live accounts: one text sent to thousands of people stops being delivered, a public reply is the only
hint that a message is waiting, and nothing arrives later than 24 hours after the last tap.
"""
from __future__ import annotations

MIN_GREETINGS = MIN_REPLIES = 10
FIRST_MESSAGE_MAX = 160
WINDOW_S = 23 * 3600                    # an hour below Meta's 24, for the queue
_WORD_TRIGGERS = ("comment_keyword", "live_comment", "dm_keyword", "story_reply")

_TEXT = {
    "placeholder": ("error", "Link {0} is an example. Put your own link there before publishing.",
                    "Ссылка {0} взята из примера. Замените её на свою перед публикацией."),
    "greetings": ("warn", "People who comment get {0} different first message(s). Make at least 10, better 20: "
                  "Instagram stops delivering one text sent to many people.",
                  "На комментарий уходит {0} разных первых сообщений. Сделайте хотя бы 10, лучше 20: одинаковый текст, "
                  "отправленный многим, Instagram перестаёт доставлять."),
    "no_reply": ("warn", "There is no reply under the comment, so people will not know that a message is waiting.",
                 "Под комментарием нет ответа, и человек не узнает, что ему написали в директ."),
    "replies": ("warn", "There are {0} different replies under the comment. Make at least 10.",
                "Под комментарием {0} разных ответов. Сделайте хотя бы 10."),
    "fallback": ("tip", "Name the code word in the replies under the comment, so people whose message got lost can "
                 "write it to you.",
                 "Назовите кодовое слово в ответах под комментарием: если сообщение потеряется, человек напишет его "
                 "в директ."),
    "no_dm": ("warn", "The word works in comments only. Add it for direct messages too, otherwise the way back "
              "does not work.",
              "Слово работает только в комментариях. Добавьте его и для директа, иначе запасной путь не сработает."),
    "long": ("tip", "The first message has {0} characters. Short ones, up to 120, get more taps.",
             "В первом сообщении {0} знаков. На короткие, до 120, нажимают чаще."),
    "window": ("warn", "Step {0} can come later than 23 hours after the last answer. Instagram will not deliver it.",
               "Шаг {0} может прийти позже чем через 23 часа после последнего ответа. Instagram его не доставит."),
    "follow": ("warn", "Step {0} checks the follow before the first tap. Instagram does not tell it that early, so "
               "everyone looks like a stranger.",
               "Шаг {0} проверяет подписку до первого нажатия. Так рано Instagram её не показывает, и все выглядят "
               "неподписанными."),
    "same_word": ("warn", "The word \"{0}\" already starts the flow {1}. Only one of them will answer.",
                  "Слово «{0}» уже запускает сценарий {1}. Ответит только один из них."),
    "same_text": ("warn", "{0} message(s) repeat word for word in the flow {1}. Change them, repeated texts look "
                  "like spam.",
                  "Сообщений, которые дословно повторяются в сценарии {1}: {0}. Измените их, повторы похожи на спам."),
}


def _variants(node: dict) -> list[str]:
    """Every text the node can send."""
    if node["type"] == "question":
        return [node["text"]]
    return [text for block in node.get("blocks", []) if block["type"] == "text"
            for text in (block["text"], *block.get("variants", ()))]


def _rows(node: dict) -> list[dict]:
    """Every button and quick reply of a message, cards included."""
    return [item for block in node.get("blocks", []) for row in [block] + block.get("cards", [])
            for item in row.get("buttons", []) + row.get("replies", [])]


def _steps(node: dict) -> list[tuple[str, int, bool]]:
    """Ways out of a node: the target, the seconds it takes and whether the person has to act."""
    if node["type"] == "question":
        out = [(node["next"], 0, True)]
        return out + ([(node["else"], node.get("timeout_s", 82800), False)] if node.get("else") else [])
    out = [(item["next"], 0, False) for item in node.get("branches", []) + node.get("variants", [])]
    out += [(node[key], node.get("seconds_max", node.get("seconds", 0)), False) for key in ("next", "else", "target") if node.get(key)]
    return out + [(item["next"], 0, True) for item in _rows(node) if item.get("next")]


def _texts(spec: dict) -> set[str]:
    return {text for node in spec["nodes"].values()
            if node["type"] in ("message", "question") for text in _variants(node)}


def _plain(word: str) -> str:
    return word.casefold().replace("ё", "е")


def _words(spec: dict) -> set[str]:
    return {_plain(word) for trigger in spec["triggers"] if trigger["type"] in _WORD_TRIGGERS
            for group in ("whole_word", "equals", "contains", "starts_with")
            for word in (trigger.get("match") or {}).get(group, [])}


def _links(spec: dict) -> set[str]:
    out = {item["url"] for node in spec["nodes"].values() for item in _rows(node) if "url" in item}
    for node in spec["nodes"].values():
        out |= {block["url"] for block in node.get("blocks", []) if "url" in block}
        out |= {card["image_url"] for block in node.get("blocks", []) for card in block.get("cards", []) if "image_url" in card}
    return out


def _before_first_tap(spec: dict) -> tuple[list[str], list[str], list[str]]:
    """First messages to a commenter, public replies, and follow checks that run before any tap."""
    nodes, first, replies, early = spec["nodes"], [], [], []
    seen, todo = set(), [spec["entry"]]
    while todo:
        node_id = todo.pop()
        if node_id in seen:
            continue
        seen.add(node_id)
        node = nodes[node_id]
        if node["type"] == "message":
            if node.get("delivery") == "comment_reply":
                replies += _variants(node)
            elif (node.get("when") or {}).get("source") != "dm":
                first += _variants(node)
        elif any(b["when"]["field"] == "contact.is_follower" for b in node.get("branches", [])):
            early.append(node_id)
        todo += [target for target, _, acted in _steps(node) if not acted]
    return first, replies, early


def _late(spec: dict) -> list[str]:
    """Messages that can leave after the 24-hour window; a tap or an answer opens a new one."""
    nodes, late = spec["nodes"], set()
    silence, todo = {spec["entry"]: 0}, [spec["entry"]]
    while todo:
        node_id = todo.pop()
        node, waited = nodes[node_id], silence[node_id]
        if waited > WINDOW_S and node["type"] in ("message", "question") and node.get("delivery") != "comment_reply":
            late.add(node_id)
            continue
        for target, seconds, acted in _steps(node):
            after = 0 if acted else min(waited + seconds, 8 * 86400)      # a loop over a delay stops growing here
            if after > silence.get(target, -1):
                silence[target] = after
                todo.append(target)
    return sorted(late)


def check(spec: dict, others: list[dict] = (), *, lang: str = "en") -> list[dict]:
    """Findings `{level, rule, text}` for a parsed spec; `others` are the other flows of the same account."""
    found: list[dict] = []

    def add(rule: str, *values) -> None:
        level, en, ru = _TEXT[rule]
        found.append({"level": level, "rule": rule, "text": (ru if lang == "ru" else en).format(*values)})

    kinds, words = {trigger["type"] for trigger in spec["triggers"]}, _words(spec)
    for link in sorted(link for link in _links(spec) if link.startswith("https://example.com")):
        add("placeholder", link)
    first, replies, early = _before_first_tap(spec)
    if kinds & {"comment_keyword", "live_comment"}:
        if len(set(first)) < MIN_GREETINGS:
            add("greetings", len(set(first)))
        if first and max(map(len, first)) > FIRST_MESSAGE_MAX:
            add("long", max(map(len, first)))
        for node_id in early:
            add("follow", node_id)
        if words and "dm_keyword" not in kinds:
            add("no_dm")
    if "comment_keyword" in kinds and not replies:
        add("no_reply")
    elif "comment_keyword" in kinds:
        if len(set(replies)) < MIN_REPLIES:
            add("replies", len(set(replies)))
        if words and not any(word in _plain(text) for text in replies for word in words):
            add("fallback")
    for node_id in _late(spec):
        add("window", node_id)
    for other in others:
        if other["id"] == spec["id"]:
            continue
        for word in sorted(words & _words(other)):
            add("same_word", word, other["id"])
        if repeated := len(_texts(spec) & _texts(other)):
            add("same_text", repeated, other["id"])
    order = {"error": 0, "warn": 1, "tip": 2}
    return sorted(found, key=lambda item: order[item["level"]])
