"""Advice about a valid flow: what makes Instagram drop the answers or leaves people without one.

The validator in `flow_spec` refuses documents that cannot run. These rules are softer. They come from running code
words on live accounts: one text sent to thousands of people stops being delivered, a public reply is the only
hint that a message is waiting, and nothing arrives later than 24 hours after the last tap.
"""
from __future__ import annotations

import re
from collections.abc import Collection, Mapping

from .flow_defs import _reached_messages
from .flow_runs import MAX_STEPS
from .flow_spec import AI_EXITS, asked_links, asks_hours, message_postbacks, product_buttons
from .texts import _HANDLE, _URLISH

MIN_GREETINGS = MIN_REPLIES = 10
FIRST_MESSAGE_MAX = 160
WINDOW_S = 23 * 3600                    # an hour below Meta's 24, for the queue
_TEMPLATE = re.compile(r"\{\{.*?\}\}")
_WORD_TRIGGERS = ("comment_keyword", "live_comment", "dm_keyword", "story_reply")
_COMMENT_TRIGGERS = ("comment_keyword", "live_comment")      # only these can be held to some posts
_NEXT_POST = object()                                       # the post a trigger waits for, not out yet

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
    "reply_link": ("error", "The public reply in step {0} contains a link. The program does not send such a reply, and the flow "
                   "stops there. Move the link to a direct message.",
                   "В ответе под комментарием в шаге {0} есть ссылка. Программа не отправит такой ответ, и сценарий на нём "
                   "остановится. Перенесите ссылку в сообщение в директ."),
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
    "hours": ("warn", "The flow asks about working hours, but they are not set, so everyone goes to \"otherwise\". Set them in "
              "the settings of the panel.",
              "Сценарий спрашивает про рабочие часы, но они не заданы, поэтому все попадают в ветку «Иначе». Задайте часы "
              "в настройках панели."),
    "links": ("warn", "The flow asks whether a link was opened, but openings are not counted, so everyone goes to "
              "\"otherwise\". Add track_links = true and public_url to account.toml and restart the program.",
              "Сценарий спрашивает, открыл ли человек ссылку, но открытия не считаются, поэтому все попадают в ветку "
              "«Иначе». Добавьте в account.toml строки track_links = true и public_url и перезапустите программу."),
    "at_once": ("warn", "Step {0} asks whether the link was opened in the same moment it is sent, when nobody has had "
                "time to open it. Put a pause before this step.",
                "Шаг {0} спрашивает, открыл ли человек ссылку, сразу после её отправки. За это время её никто не успеет "
                "открыть. Поставьте перед этим шагом паузу."),
    "payments": ("warn", "The flow sells {0}, but the server has no secret of the payment service, so nobody who pays "
                 "gets the tag. The section Payments in the settings shows what is missing.",
                 "Сценарий продаёт {0}, но на сервере нет ключа сервиса оплаты, поэтому после оплаты никто не получит "
                 "метку. Чего не хватает, показано в настройках в разделе «Оплата»."),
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
    if node["type"] == "booking":
        return [text for key, text in node.items() if key.endswith("_text")]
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
    if node["type"] == "booking":
        ways = (("booked", 0, True), ("none", 0, False), ("timeout", node.get("timeout_s", 82800), False))
        return [(node[key], seconds, acted) for key, seconds, acted in ways if node.get(key)]
    out = [(item["next"], 0, False) for item in node.get("branches", []) + node.get("variants", [])]
    out += [(node[key], node.get("seconds_max", node.get("seconds", 0)), False) 
            for key in ("next", "else", "target", *AI_EXITS) if node.get(key)]
    return out + [(item["next"], 0, True) for item in _rows(node) if item.get("next")]


def _texts(spec: dict) -> set[str]:
    return {text for node in spec["nodes"].values()
            if node["type"] in ("message", "question") for text in _variants(node)}


def _plain(word: str) -> str:
    return word.casefold().replace("ё", "е")


def _trigger_words(trigger: dict) -> set[str]:
    return {_plain(word) for group in ("whole_word", "equals", "contains", "starts_with")
            for word in (trigger.get("match") or {}).get(group, [])}


def _words(spec: dict) -> set[str]:
    return set().union(*(_trigger_words(trigger) for trigger in spec["triggers"] if trigger["type"] in _WORD_TRIGGERS))


def _posts(spec: dict, trigger: dict, bound: Mapping[tuple[str, str], str]) -> set | None:
    """The posts a trigger answers under; None when the post does not matter."""
    match = trigger.get("match") or {}
    if trigger["type"] not in _COMMENT_TRIGGERS:
        return None
    if match.get("next_media"):
        return {bound.get((spec["id"], trigger.get("id")), _NEXT_POST)}
    return set(match.get("media_ids") or ()) or None


def _clashing(spec: dict, other: dict, bound: Mapping[tuple[str, str], str]) -> set[str]:
    """The words of `spec` that `other` answers too: for the same kind of event and under a post both take."""
    found: set[str] = set()
    for mine in spec["triggers"]:
        for theirs in other["triggers"]:
            if mine["type"] != theirs["type"] or mine["type"] not in _WORD_TRIGGERS:
                continue
            a, b = _posts(spec, mine, bound), _posts(other, theirs, bound)
            if a is None or b is None or a & b:
                found |= _trigger_words(mine) & _trigger_words(theirs)
    return found


def _links(spec: dict) -> set[str]:
    out = {item["url"] for node in spec["nodes"].values() for item in _rows(node) if "url" in item}
    for node in spec["nodes"].values():
        out |= {block["url"] for block in node.get("blocks", []) if "url" in block}
        out |= {card["image_url"] for block in node.get("blocks", []) for card in block.get("cards", []) if "image_url" in card}
    return out


def _commented(node: dict) -> bool:
    """Whether a message step speaks to somebody who came by a comment."""
    return (node.get("when") or {}).get("source") in (None, "comment")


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
        if node["type"] == "message" and _commented(node):
            if node.get("delivery") == "comment_reply":
                replies += _variants(node)
            else:
                first += _variants(node)
                if message_postbacks(node):          # the run waits for the tap; only a public reply leaves with it
                    public = nodes.get(node.get("next"), {})
                    if public.get("delivery") == "comment_reply" and _commented(public):
                        replies += _variants(public)
                    continue
        elif any(b["when"]["field"] == "contact.is_follower" for b in node.get("branches", [])):
            early.append(node_id)
        todo += [target for target, _, acted in _steps(node) if not acted]
    return first, replies, early


def _late(spec: dict) -> list[str]:
    """Messages that can leave after the 24-hour window; a tap or an answer opens a new one."""
    nodes, late = spec["nodes"], set()
    longest: dict[str, int] = {}            # the longest silence a step was reached with, in as many steps or fewer
    reached = {spec["entry"]: 0}            # the steps a run can be at after as many moves, with the silence before them
    for _ in range(MAX_STEPS):              # a run makes no more, whatever it loops over
        following: dict[str, int] = {}
        for node_id, waited in reached.items():
            if waited <= longest.get(node_id, -1):
                continue
            longest[node_id] = waited
            node = nodes[node_id]
            if waited > WINDOW_S and node["type"] in ("message", "question", "ai_answer", "booking") \
                    and node.get("delivery") != "comment_reply":
                late.add(node_id)
                continue
            for target, seconds, acted in _steps(node):
                following[target] = max(0 if acted else waited + seconds, following.get(target, 0))
        reached = following
    return sorted(late)


def _asked_at_once(spec: dict) -> list[str]:
    """Conditions about a link that run right after the message with it: no pause, tap or answer in between."""
    nodes, found = spec["nodes"], set()
    asked = {node_id: {key.partition(".")[0] for key in asked_links(node)} for node_id, node in nodes.items()}
    for sender in set().union(*asked.values()):
        seen, todo = set(), [sender]
        while todo:
            node_id = todo.pop()
            if node_id in seen or node_id not in nodes:
                continue
            seen.add(node_id)
            if sender in asked[node_id]:
                found.add(node_id)
            if "until" not in nodes[node_id]:
                todo += [target for target, seconds, acted in _steps(nodes[node_id]) if not acted and not seconds]
    return sorted(found)


def check(spec: dict, others: list[dict] = (), *, lang: str = "en", hours_set: bool = True,
          links_counted: bool = True, unpaid: Collection[str] = (), live: list[dict] | None = None,
          bound: Mapping[tuple[str, str], str] | None = None) -> list[dict]:
    """Findings `{level, rule, text}` for a parsed spec; `others` are the other flows of the same account and `unpaid`
    the payment products whose service has no secret here. `live` are the published versions of the running flows,
    None when the caller does not know them and `others` stand in. `bound` names the post of each `next_media` trigger
    that has one, by flow and trigger."""
    found: list[dict] = []

    def add(rule: str, *values) -> None:
        level, en, ru = _TEXT[rule]
        found.append({"level": level, "rule": rule, "text": (ru if lang == "ru" else en).format(*values)})

    kinds, words = {trigger["type"] for trigger in spec["triggers"]}, _words(spec)
    for link in sorted(link for link in _links(spec) if link.startswith("https://example.com")):
        add("placeholder", link)
    # Only a comment under a post gets a public reply: a live video has none, so a link there stops nothing.
    public = {node_id for node_id, source, live, _ in _reached_messages(spec) if source == "comment" and not live}
    for node_id, node in sorted(spec["nodes"].items()):
        if node_id in public and node.get("delivery") == "comment_reply" \
                and any(_URLISH.search(_HANDLE.sub(" ", _TEMPLATE.sub(" ", text))) for text in _variants(node)):
            add("reply_link", node_id)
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
    if not hours_set and any(map(asks_hours, spec["nodes"].values())):
        add("hours")
    if not links_counted and any(map(asked_links, spec["nodes"].values())):
        add("links")
    sold = {btn["product"] for node in spec["nodes"].values() for _, btn in product_buttons(node)}
    for product in sorted(sold & {*unpaid}):
        add("payments", product)
    for node_id in _asked_at_once(spec):
        add("at_once", node_id)
    drafts = {other["id"]: other for other in others}
    answering = drafts if live is None else {other["id"]: other for other in live}
    for other_id in sorted(drafts.keys() | answering.keys()):
        if other_id == spec["id"]:
            continue
        if other_id in answering:
            for word in sorted(_clashing(spec, answering[other_id], bound or {})):
                add("same_word", word, other_id)
        if other_id in drafts and (repeated := len(_texts(spec) & _texts(drafts[other_id]))):
            add("same_text", repeated, other_id)
    order = {"error": 0, "warn": 1, "tip": 2}
    return sorted(found, key=lambda item: order[item["level"]])
