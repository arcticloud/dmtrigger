"""Pure single-node evaluation of a validated FlowSpec graph. No Store, no IO, no sends.

Contract: docs/flow-schema.md (node semantics, delivery rules, channel limits).
The driver owns scheduling and every side effect; this module only decides the
successor and describes the effects.
"""
from __future__ import annotations

import random
import re
from copy import deepcopy
from datetime import datetime, timezone

from . import booking, hours, links
from . import render as render_mod
from .entrypoints import AD_ID, ENTRY_EVENTS, REF, run_source, trigger_context
from .flow_spec import (AI_EXITS, CARD_TEXT_MAX, QUESTION_RETRIES_DEFAULT, QUESTION_TIMEOUT_DEFAULT_S, TEXT_BUTTONS_CHARS, TEXT_PLAIN_BYTES, TEXT_PUBLIC_CHARS,
                        ValidationError, _exact_fields, _is_finite_js, _is_int,
                        _is_num, _ok_str, _scan_json_values, asked_products, link_buttons, product_buttons)
from .texts import _HANDLE, _URLISH


class RuntimeValidationError(ValueError):
    """Malformed rendered content at runtime; `code` is safe to log and show.

    Never embeds contact text: only a stable code and the node id travel out.
    """

    def __init__(self, code: str, node_id: str):
        self.code = code
        self.node_id = node_id
        super().__init__(f"runtime validation failed: {code} (node {node_id!r})")


def _rfc3339(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _fmt_ok(epoch: float) -> bool:
    """The UTC RFC 3339 formatter must be able to represent this instant
    on this platform (Windows and Linux bounds differ at the edges)."""
    try:
        _rfc3339(epoch)
    except (OSError, OverflowError, ValueError):
        return False
    return True


def _ctx_for_render(context: dict, now_epoch: float) -> dict:
    """A copy of the context with `now` overridden from the injected epoch seconds."""
    out = dict(context)
    out["now"] = _rfc3339(now_epoch)
    return out


def contact_context(contact: dict, contact_id: str) -> dict:
    """The part of the render context that belongs to the person."""
    fields = contact.get("fields")
    return {"contact": {**contact, "ig_id": contact_id}, "field": dict(fields) if isinstance(fields, dict) else {}}


def render_for_contact(template: str, contact: dict, contact_id: str, *, now: float,
                       booking: dict | None = None) -> str:
    """The text of a message sent outside a flow (broadcast, sequence, contact send), by the rules of a flow DM."""
    context = {**contact_context(contact, contact_id), "booking": booking or {}}
    return render_mod.render_text(template, _ctx_for_render(context, now))


def _button_out(btn: dict) -> dict:
    """Validated GraphSpec button shape; postbacks preserve id/next, urls preserve url or product."""
    if btn.get("type") == "postback":
        return {"id": btn["id"], "type": "postback", "title": btn["title"], "next": btn["next"]}
    link = "url" if "url" in btn else "product"
    return {"id": btn["id"], "type": "url", "title": btn["title"], link: btn[link]}


def _reject_links(text: str, node_id: str) -> None:
    """A private first reply and a public reply carry no link; an @handle is a mention, not a link."""
    if _URLISH.search(_HANDLE.sub(" ", text)):
        raise RuntimeValidationError("link_in_private_reply", node_id)


_USERNAME = re.compile(r"(?<!@)(?=\{\{\s*contact\.username\s*\}\})")


def _mention_dotted_username(template: str, ctx: dict) -> str:
    """`maya.bakes` reads as a link and would block the reply to a comment; `@maya.bakes` is a mention."""
    contact = ctx.get("contact")
    username = contact.get("username") if isinstance(contact, dict) else None
    if isinstance(username, str) and _URLISH.search(username):
        return _USERNAME.sub("@", template)
    return template


def _block(node: dict, kind: str) -> dict | None:
    return next((b for b in node.get("blocks") or [] if isinstance(b, dict) and b.get("type") == kind), None)


def _with_wait(effect: dict, entries: list[dict]) -> list[dict]:
    """The message effect plus a wait when one of its buttons or quick replies continues the graph."""
    postbacks = [e for e in entries if e.get("type") == "postback"]
    return [effect, {"type": "wait", "buttons": postbacks}] if postbacks else [effect]


def _cards_effects(block: dict, ctx: dict, node_id: str) -> list[dict]:
    if ctx.get("private_reply_pending") is True:
        raise RuntimeValidationError("first_reply", node_id)
    cards, entries = [], []
    for card in block["cards"]:
        out: dict = {"title": render_mod.render_text(card["title"], ctx)}
        if "subtitle" in card:
            subtitle = render_mod.render_text(card["subtitle"], ctx)
            if subtitle.strip():
                out["subtitle"] = subtitle
        if not out["title"].strip() or max(len(text) for text in out.values()) > CARD_TEXT_MAX:
            raise RuntimeValidationError("card_text_limit", node_id)
        if "image_url" in card:
            out["image_url"] = card["image_url"]
        if card.get("buttons"):
            out["buttons"] = [_button_out(b) for b in card["buttons"]]
            entries += out["buttons"]
        cards.append(out)
    text = "\n".join(card["title"] for card in cards)          # what the transcript and the simulator show
    return _with_wait({"type": "message", "delivery": "dm", "text": text, "buttons": [], "cards": cards}, entries)


def _pick_text(block: dict, ctx: dict, seed: int, step: int) -> str:
    """One of the texts of a message. Those that need something unknown about the person are left out."""
    texts = [block["text"], *block.get("variants", ())]
    if len(texts) == 1:
        return texts[0]
    return random.Random(f"{seed}:{step}:text").choice([text for text in texts if render_mod.complete(text, ctx)] or texts)


def _message_effects(node: dict, ctx: dict, node_id: str, seed: int, step: int) -> list[dict]:
    blocks = node.get("blocks") or []
    cards_block = _block(node, "cards")
    if cards_block is not None:
        return _cards_effects(cards_block, ctx, node_id)
    text_block = next((b for b in blocks if isinstance(b, dict) and b.get("type") == "text"), None)
    if text_block is None:
        raise RuntimeValidationError("missing_text_block", node_id)
    buttons_block = next((b for b in blocks if isinstance(b, dict) and b.get("type") == "buttons"), None)
    raw_buttons = list(buttons_block["buttons"]) if buttons_block else []
    image, quick = _block(node, "image"), _block(node, "quick_replies")

    if node.get("delivery") == "comment_reply":
        delivery = "comment_reply"
    elif ctx.get("private_reply_pending") is True:
        delivery = "private_reply"
    else:
        delivery = "dm"
    template = _pick_text(text_block, ctx, seed, step)
    if delivery != "dm":
        template = _mention_dotted_username(template, ctx)
    text = render_mod.render_text(template, ctx)

    if delivery == "comment_reply":
        if len(text) > TEXT_PUBLIC_CHARS:
            raise RuntimeValidationError("text_limit_public", node_id)
        if raw_buttons:
            raise RuntimeValidationError("public_reply_buttons", node_id)
        _reject_links(text, node_id)            # the text of the commenter must not become a link in the owner's name
        return [{"type": "message", "delivery": "comment_reply", "text": text, "buttons": []}]

    if delivery == "private_reply":
        if image or quick:
            raise RuntimeValidationError("first_reply", node_id)
        # the automatic first reply to a comment: exactly one postback button, no link
        if len(raw_buttons) != 1 or raw_buttons[0].get("type") != "postback":
            raise RuntimeValidationError("private_reply_postback", node_id)
        _reject_links(text, node_id)

    if raw_buttons:
        if len(text) > TEXT_BUTTONS_CHARS:
            raise RuntimeValidationError("text_limit_buttons", node_id)
    elif len(text.encode("utf-8")) > TEXT_PLAIN_BYTES:
        raise RuntimeValidationError("text_limit_plain", node_id)

    buttons = [_button_out(b) for b in raw_buttons]
    effect = {"type": "message", "delivery": delivery, "text": text, "buttons": buttons}
    if image:
        effect["image"] = image["url"]
    entries = buttons
    if quick:
        effect["quick_replies"] = [{"id": r["id"], "title": r["title"], "next": r["next"]} for r in quick["replies"]]
        entries = [{**r, "type": "postback"} for r in effect["quick_replies"]]
    return _with_wait(effect, entries)


def _question_effects(node: dict, ctx: dict, node_id: str) -> list[dict]:
    if ctx.get("private_reply_pending") is True:
        raise RuntimeValidationError("first_reply", node_id)
    text = render_mod.render_text(node["text"], ctx)
    retry_text = render_mod.render_text(node.get("retry_text", node["text"]), ctx)
    if max(len(t.encode("utf-8")) for t in (text, retry_text)) > TEXT_PLAIN_BYTES:
        raise RuntimeValidationError("text_limit_plain", node_id)
    return [{"type": "message", "delivery": "dm", "text": text, "buttons": []},
            {"type": "question", "retry_text": retry_text,
             "retries_left": node.get("max_retries", QUESTION_RETRIES_DEFAULT),
             "timeout_s": node.get("timeout_s", QUESTION_TIMEOUT_DEFAULT_S)}]


def _ai_answer(node: dict, ctx: dict, node_id: str) -> dict:
    """`ctx["ai"]` is what came back from the model, or the exit the tester picked: the model is never asked here."""
    if ctx.get("private_reply_pending") is True:
        raise RuntimeValidationError("first_reply", node_id)
    answer = ctx.get("ai") or {"exit": None}
    if answer["exit"] != "answered":
        return {"next": node.get(answer["exit"]), "effects": []}
    return {"next": node.get("answered"),
            "effects": [{"type": "message", "delivery": "dm", "text": answer["text"], "buttons": [], "ai": True,
                         **({"ai_note": True} if answer.get("ai_note") else {})}]}


_EMAIL = re.compile(r"[^\s@<>,;:\"()]+@[^\s@<>,;:\"()]+\.[^\s@<>,;:\"().]{2,}")
_PHONE = re.compile(r"\+?[0-9]{7,15}")
_NUMBER = re.compile(r"[+-]?[0-9]{1,15}(?:\.[0-9]{1,9})?")
_THOUSANDS = re.compile(r"[+-]?[1-9][0-9]{0,2}(?:,[0-9]{3})+(?:\.[0-9]+)?")


def parse_answer(fmt: str, text: str) -> str | int | float | None:
    """The value of a typed answer, or None when it does not fit the question's format."""
    text = text.strip()
    if fmt == "email":
        return text if len(text) <= 254 and _EMAIL.fullmatch(text) else None
    if fmt == "phone":
        phone = re.sub(r"[\s().-]", "", text)
        return phone if _PHONE.fullmatch(phone) else None
    if fmt == "number":
        number = re.sub(r"\s", "", text)
        number = number.replace(",", "" if _THOUSANDS.fullmatch(number) else ".")
        if not _NUMBER.fullmatch(number):
            return None
        return float(number) if "." in number else int(number)
    return text or None


def _delay_next_and_effect(node: dict, now_epoch: float, seed: int, step: int) -> tuple[str, list[dict]]:
    if "seconds" in node:
        seconds = node["seconds"]
        if "seconds_max" in node:
            seconds = random.Random(f"{seed}:{step}:delay").randint(seconds, node["seconds_max"])
        due_at = now_epoch + seconds
    else:
        dt = datetime.fromisoformat(node["until"].replace("Z", "+00:00"))
        due_at = dt.timestamp()
        if due_at < now_epoch:          # a past absolute time is due immediately
            due_at = now_epoch
    return node["next"], [{"type": "delay", "due_at": due_at}]


def _condition_next(node: dict, ctx: dict) -> str:
    for br in node.get("branches") or []:
        if render_mod.matches(br["when"], ctx):
            return br["next"]
    return node["else"]


def _pick_variant(node: dict, seed: int, step: int) -> int:
    rng = random.Random(f"{seed}:{step}")
    variants = node["variants"]
    total = sum(v["weight"] for v in variants)
    draw = rng.randrange(total)        # integer weighted draw
    acc = 0
    for index, v in enumerate(variants):
        acc += v["weight"]
        if draw < acc:
            return index
    return len(variants) - 1


_SIM_INPUT_FIELDS = ("contact", "fields", "event", "seed", "now", "presses", "answers", "account", "links",
                     "payments", "ai_exits", "bookings")
# canonical contract event type names; comment/dm are the simulation shorthand
_EVENT_TYPES = frozenset(("comment", "dm", "postback", "story_reply", "story_mention",
                          "external_event", "tag_added", "field_changed",
                          "welcome", "default_reply", "live_comment", *ENTRY_EVENTS))


def _products(spec: dict) -> set[str]:
    """The payment products a flow sells or asks about."""
    return {btn["product"] for node in spec["nodes"].values() for _, btn in product_buttons(node)}.union(
        *(asked_products(node) for node in spec["nodes"].values()))


def _simulation_context(spec: dict, inputs: dict) -> tuple[dict, int, float, list[str]]:
    """Validate SimulationInput and build the trusted simulation context.

    Returns `(context, seed, now, presses)`. Raises the existing FlowSpec
    ValidationError with JSON Pointer paths for unknown keys and bad shapes.
    Never mutates `spec` or `inputs`: the context owns shallow copies of the
    contact, fields, event and flow variables.
    """
    if not isinstance(inputs, dict):
        raise ValidationError([("", "simulation input must be an object")])
    errs: list[tuple[str, str]] = []
    _exact_fields(errs, "", inputs, (), _SIM_INPUT_FIELDS)
    for key in ("contact", "fields", "event"):
        if key not in inputs:
            continue
        v = inputs[key]
        if isinstance(v, dict):
            _scan_json_values(v, f"/{key}", errs)
        else:
            errs.append((f"/{key}", f"{key} must be an object when supplied"))
    seed = inputs.get("seed", 0)
    if not _is_int(seed):
        # a bool is not an integer here: JSON true/false is not a seed
        errs.append(("/seed", "seed must be an integer"))
        seed = 0
    now = inputs.get("now", 0)
    if not _is_num(now) or not _is_finite_js(now) or not _fmt_ok(now):
        # NaN/Infinity, non-numbers, ints beyond 2**53-1 and timestamps the
        # RFC 3339 formatter cannot represent all fail
        errs.append(("/now", "now must be a finite Unix timestamp"))
        now = 0
    if isinstance(now, int) and not isinstance(now, bool):
        now = float(now)
    presses = inputs.get("presses", [])
    if not isinstance(presses, list) or any(not _ok_str(p) for p in presses):
        errs.append(("/presses", "presses must be an array of strings"))
        presses = []
    answers = inputs.get("answers", [])
    if not isinstance(answers, list) or any(a is not None and not _ok_str(a) for a in answers):
        errs.append(("/answers", "answers must be an array of strings or nulls"))
    exits = inputs.get("ai_exits", [])
    if not isinstance(exits, list) or any(item not in AI_EXITS for item in exits):
        errs.append(("/ai_exits", f"ai_exits must be an array of {', '.join(AI_EXITS)}"))
    account = inputs.get("account", {})
    if not isinstance(account, dict):
        errs.append(("/account", "account must be an object when supplied"))
    else:
        _exact_fields(errs, "/account", account, (), ("is_open",))
        if type(account.get("is_open", True)) is not bool:
            errs.append(("/account/is_open", "is_open must be true or false"))
    opened = inputs.get("links", {})
    if not isinstance(opened, dict) or any(type(value) is not bool for value in opened.values()):
        errs.append(("/links", "links must be an object of true and false"))
    elif opened.keys() - link_buttons(spec["nodes"]):
        errs.append(("/links", "links names a button that is no link of this flow: <node id>.<button id> required"))
    paid = inputs.get("payments", {})
    if not isinstance(paid, dict) or any(type(value) is not bool for value in paid.values()):
        errs.append(("/payments", "payments must be an object of true and false"))
    elif paid.keys() - _products(spec):
        errs.append(("/payments", "payments names a product that this flow does not use"))
    booked = inputs.get("bookings", {})
    if not isinstance(booked, dict) or not all(_is_int(at) and _fmt_ok(at) for at in booked.values()):
        errs.append(("/bookings", "bookings must be an object of services and Unix times"))
    if errs:
        raise ValidationError(errs)

    event = inputs.get("event")
    if not isinstance(event, dict):
        # a missing event defaults to dm for a plain preview
        event = {"type": "dm"}
    etype = event.get("type")
    if not _ok_str(etype) or etype not in _EVENT_TYPES:
        # an unknown type cannot be a trusted simulated source
        raise ValidationError([(f"/event/type",
                                f"event type must be one of {sorted(_EVENT_TYPES)}")])
    for key, pattern in (("ref", REF), ("ad_id", AD_ID)):
        if event.get(key) is not None and not (_ok_str(event[key]) and pattern.fullmatch(event[key])):
            raise ValidationError([(f"/event/{key}", f"Meta never sends such a value as {key}")])
    source = "comment" if etype == "live_comment" else run_source(etype)

    context = {
        "contact": dict(inputs.get("contact") or {}),
        "field": dict(inputs.get("fields") or {}),
        "flow": dict(spec.get("variables") or {}),
        "message": {"text": event.get("text") or ""},
        "trigger": trigger_context(event),
        "source": source,
        "private_reply_pending": source == "comment",
    }
    if etype == "live_comment":
        context["live"] = True
    return context, seed, now, presses


def evaluate(spec: dict, node_id: str, context: dict, *, seed: int, step: int, now: float) -> dict:
    """Evaluate one FlowSpec node without side effects.

    Returns `{next: str | None, effects: list[dict]}`, for a randomizer also the
    index of the chosen `variant`. `next` is the ordinary
    successor (None after `end` or a message without `next`); the driver decides
    whether to defer it behind a wait/delay or to send an explicit public reply
    separately, as documented in flow-schema.md.
    """
    nodes = spec.get("nodes", {})
    node = nodes.get(node_id)
    if not isinstance(node, dict):
        raise RuntimeValidationError("unknown_node", node_id)
    ctx = _ctx_for_render(context, now)
    t = node.get("type")

    if t == "end":
        return {"next": None, "effects": []}
    if t in ("start", "goto"):
        target = node.get("next") if t == "start" else node.get("target")
        return {"next": target, "effects": []}
    if t == "message":
        when = node.get("when")
        if isinstance(when, dict) and when.get("source") is not None \
                and ctx.get("source") != when["source"]:
            return {"next": node.get("next"), "effects": []}
        if ctx.get("live") and node.get("delivery") == "comment_reply":
            return {"next": node.get("next"), "effects": []}      # Meta has no public replies under a live video
        return {"next": node.get("next"), "effects": _message_effects(node, ctx, node_id, seed, step)}
    if t == "condition":
        return {"next": _condition_next(node, ctx), "effects": []}
    if t == "randomizer":
        variant = _pick_variant(node, seed, step)
        return {"next": node["variants"][variant]["next"], "effects": [], "variant": variant}
    if t == "delay":
        nxt, effects = _delay_next_and_effect(node, now, seed, step)
        return {"next": nxt, "effects": effects}
    if t == "action":
        return {"next": node["next"],
                "effects": [{"type": "action", "actions": deepcopy(node["actions"])}]}
    if t == "question":
        return {"next": node["next"], "effects": _question_effects(node, ctx, node_id)}
    if t == "ai_answer":
        return _ai_answer(node, ctx, node_id)
    raise RuntimeValidationError("unknown_node_type", node_id)


_NO_ANSWER = object()
PAYMENT_EXAMPLE = "https://example.com/payment"        # for a simulation that does not know the products
AI_PLACEHOLDER = "[AI answer]"         # the simulator never asks the model
# The lifetime step cap of docs/flow-schema.md: 100 node visits per simulation.
_STEP_CAP = 100


def _append_trace(trace: list, node_id: str, t: str, at: float, state: str) -> None:
    trace.append({"node_id": node_id, "type": t, "at": at, "state": state})


def _is_public_reply(spec: dict, node_id: str) -> bool:
    node = spec["nodes"].get(node_id)
    return isinstance(node, dict) and node.get("delivery") == "comment_reply"


def _sim_message(node_id: str, at: float, effect: dict) -> dict:
    """One simulated message; image, quick_replies and cards appear only when the message has them."""
    return {"node_id": node_id, "at": at,
            **{key: deepcopy(value) for key, value in effect.items() if key != "type"}}


def _add_payment_links(node_id: str, effects: list[dict], products: dict[str, str] | None) -> None:
    """Give the buttons that sell a product its address, like payments.button_url in a live run."""
    holders = [holder for effect in effects for holder in (effect, *effect.get("cards", ()))]
    for btn in (btn for holder in holders for btn in holder.get("buttons", ()) if "product" in btn):
        if products is not None and btn["product"] not in products:
            raise RuntimeValidationError("payment_product_missing", node_id)
        btn["url"] = PAYMENT_EXAMPLE if products is None else products[btn["product"]]


def _sim_links(node_id: str, effect: dict, given: dict, tracking: dict | None) -> dict[str, bool]:
    """What a condition will know about the link buttons of one simulated message, like `links.opened` in a live run."""
    rows = [*effect["buttons"], *(btn for card in effect.get("cards", ()) for btn in card.get("buttons", ()))]
    buttons = [(f"{node_id}.{btn['id']}", btn) for btn in rows if btn["type"] == "url"]
    known = {key for key, _ in links.counted(effect, buttons, tracking)}
    return {key: given.get(key, False) for key, _ in buttons if key in known or key in given}


def _run_public_fallback(spec: dict, node_id: str, ctx: dict, seed: int,
                          step: int, at: float, trace: list, messages: list) -> None:
    """The separate public reply branch: one message node, no wait, no press.

    It shares the comment context, counts against the step cap and always
    ends the branch (its next must be absent or end by the spec rules).
    """
    out = evaluate(spec, node_id, ctx, seed=seed, step=step, now=at)
    for eff in out["effects"]:
        if eff["type"] == "message":
            messages.append(_sim_message(node_id, at, eff))
    _append_trace(trace, node_id, "message", at, "running")


def simulate(spec: dict, inputs: dict, *, schedule: dict | None = None, tracking: dict | None = links.ASSUMED,
             products: dict[str, str] | None = None, desk: booking.Desk | None = None) -> dict:
    """Run a FlowSpec graph to its end purely, per docs/flow-schema.md.

    Returns `{state, trace, messages}`; trace items are `{node_id,type,at,state}`,
    message items `{node_id,at,delivery,text,buttons}`. Virtual time starts at
    the supplied `now`, advances to each delay's `due_at`, and presses are
    consumed in order by button id while a run waits for a postback. `answers`
    are consumed in order by questions; null means no answer until the timeout. `ai_exits` are
    consumed in order by AI answers; the model is not asked, so the run waits without one. Nothing
    is mutated, sent or stored: fields update a local map only, actions appear
    as visited nodes without work, and the step cap bounds every loop.
    `schedule` holds the saved working hours: they are compared with the virtual
    time of each condition, unless `inputs.account.is_open` decides. `tracking` is the
    saved setting of counted links, None when they are not counted: then a condition
    knows only the links that `inputs.links` names. `products` are the addresses of the
    payment products by id, None when nobody knows them. `inputs.payments` tells which
    of them the person has paid for; nothing is ordered here.
    `desk` holds the services and the taken times: the simulation
    offers what is free at its virtual time and books in a copy only. At a list of times the press `timeout` is silence.
    """
    from .flow_spec import parse_spec

    spec = parse_spec(spec)                # one validation pass; never mutates
    context, seed, now, presses = _simulation_context(spec, inputs)
    nodes = spec["nodes"]

    ctx = dict(context)
    trace: list[dict] = []
    messages: list[dict] = []
    at = now
    node_id: str | None = spec["entry"]
    steps = 0
    state = "running"
    press_idx = 0
    answers = iter(inputs.get("answers", []))
    ai_exits = iter(inputs.get("ai_exits", []))
    forced_open = inputs.get("account", {}).get("is_open")
    ctx["link"], ctx["payment"] = {}, {key: inputs.get("payments", {}).get(key, False) for key in _products(spec)}
    desk = deepcopy(desk) if desk is not None else booking.Desk()
    for number, (service, starts_at) in enumerate(inputs.get("bookings", {}).items(), 1):
        if service not in desk.services:
            raise ValidationError([("/bookings", f"there is no service {service!r}")])
        desk.book(service, starts_at, "confirmed", number)
    pick = ""

    while node_id is not None and steps < _STEP_CAP:
        node = nodes.get(node_id)
        if not isinstance(node, dict):
            state = "failed"
            _append_trace(trace, node_id, "unknown", at, "failed")
            break
        t = node.get("type")
        if t == "condition":
            ctx["account"] = hours.account_context(hours.open_at(schedule, at) if forced_open is None else forced_open)
        elif t == "ai_answer":
            ctx["ai"] = {"exit": next(ai_exits, None), "text": AI_PLACEHOLDER}
        if booking.mentioned(node):
            ctx["booking"] = booking.facts(desk, at, str(node))
        # a public reply node in the original wait chain never runs here; the
        # documented shape keeps the ordinary successor in evaluate()
        try:
            if t == "booking":
                out = booking.step(node, node_id, pick, desk, ctx, now=at)
            else:
                out = evaluate(spec, node_id, ctx, seed=seed, step=steps, now=at)
            if t == "message":
                _add_payment_links(node_id, out["effects"], products)
        except RuntimeValidationError:
            state = "failed"
            _append_trace(trace, node_id, t or "unknown", at, "failed")
            break
        steps += 1

        if t == "action":
            _apply_sim_actions(ctx["field"], node.get("actions") or [])
            _append_trace(trace, node_id, t, at, "running")
            node_id = out["next"]
            continue

        if t == "delay":
            due = out["effects"][0]["due_at"] if out["effects"] else at
            if not _fmt_ok(due):
                # a relative delay past the supported date range ends cleanly
                state = "failed"
                _append_trace(trace, node_id, t, at, "failed")
                break
            at = due
            _append_trace(trace, node_id, t, at, "delayed")
            node_id = out["next"]
            continue

        if t == "question":
            sent, question = out["effects"]
            messages.append(_sim_message(node_id, at, sent))
            _append_trace(trace, node_id, t, at, "running")
            asked, node_id = node_id, node.get("else")
            for retries_left in range(question["retries_left"], -1, -1):
                reply = next(answers, _NO_ANSWER)
                if reply is _NO_ANSWER:
                    state = "waiting"
                    break
                if reply is None:
                    at += question["timeout_s"]
                    break
                value = parse_answer(node["format"], reply)
                if value is not None:
                    root, _, key = node["save_to"].partition(".")
                    ctx[root][key] = value
                    node_id = out["next"]
                    break
                if retries_left:
                    messages.append(_sim_message(asked, at, {**sent, "text": question["retry_text"]}))
            if state == "waiting":
                trace[-1]["state"] = state
                break
            continue

        if t == "ai_answer":
            messages.extend(_sim_message(node_id, at, effect) for effect in out["effects"])
            if ctx["ai"]["exit"] is None:
                state = "waiting"
            _append_trace(trace, node_id, t, at, state)
            if state == "waiting":
                break
            node_id = out["next"]
            continue

        if t == "booking":
            messages += [_sim_message(node_id, at, eff) for eff in out["effects"]]
            choices = [reply["id"] for eff in out["effects"] for reply in eff.get("quick_replies", ())]
            _append_trace(trace, node_id, t, at, "running")
            pick = ""
            if choices:
                press = presses[press_idx] if press_idx < len(presses) else None
                press_idx += 1
                if press == "timeout":
                    at += booking.timeout_s(node)
                    node_id = node.get("timeout")
                elif press in choices:
                    pick = press
                else:
                    state = "waiting" if press is None else "failed"
                    trace[-1]["state"] = state
                    break
            else:
                node_id = out["next"]
            continue

        if t == "message":
            postbacks = []
            for eff in out["effects"]:
                if eff["type"] == "message":
                    messages.append(_sim_message(node_id, at, eff))
                    ctx["link"].update(_sim_links(node_id, eff, inputs.get("links", {}), tracking))
                    if eff["delivery"] == "private_reply":
                        ctx["private_reply_pending"] = False
                elif eff["type"] == "wait":
                    postbacks = eff["buttons"]
            if postbacks:
                # the separate public fallback branch runs immediately, on the
                # comment context, and never consumes the original wait
                trace_index = len(trace)
                _append_trace(trace, node_id, t, at, "waiting")
                nxt = out["next"]
                if ctx["source"] == "comment" and not ctx.get("live") and isinstance(nxt, str) \
                        and _is_public_reply(spec, nxt):
                    if steps >= _STEP_CAP:
                        state = "failed"
                        trace[trace_index]["state"] = state
                        break
                    try:
                        _run_public_fallback(spec, nxt, ctx, seed, steps, at, trace, messages)
                    except RuntimeValidationError:
                        state = "failed"
                        _append_trace(trace, nxt, "message", at, state)
                        break
                    steps += 1
                press = presses[press_idx] if press_idx < len(presses) else None
                if press is None:
                    state = "waiting"
                    break
                hit = next((b for b in postbacks if b["id"] == press), None)
                if hit is None:
                    # a bad press never advances the run: deterministic failed trace
                    state = "failed"
                    trace[trace_index]["state"] = state
                    break
                press_idx += 1
                trace[trace_index]["state"] = "running"
                ctx["private_reply_pending"] = False
                node_id = hit["next"]
                continue
            _append_trace(trace, node_id, t, at, "running")
            node_id = out["next"]
            continue

        # start / goto / condition / randomizer / end
        node_state = "done" if t == "end" else "running"
        _append_trace(trace, node_id, t, at, node_state)
        node_id = out["next"]
        if t == "end":
            state = "done"
            break

    if state == "running":
        state = "done" if node_id is None else "failed"
        trace[-1]["state"] = state

    return {"state": state, "trace": trace, "messages": messages}


def _apply_sim_actions(fields: dict, actions: list[dict]) -> None:
    """Apply only set/unset field mutations, in order, to the local field map."""
    for a in actions:
        if not isinstance(a, dict):
            continue
        if a.get("type") == "set_field":
            fields[a["field"]] = deepcopy(a["value"])
        elif a.get("type") == "unset_field":
            fields.pop(a["field"], None)
