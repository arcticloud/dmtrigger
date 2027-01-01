"""`dmtrigger demo`: the real engine, worker and API over a throwaway database, without Meta.

Nothing here talks to the network. A week of webhooks is replayed through the normal ingest path on a virtual
clock, so contacts, conversations, runs and analytics are produced by the product itself and not painted in.
"""
from __future__ import annotations

import functools
import json
import random
import tempfile
import threading
import time
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from . import (api, api_tokens, audit, broadcasts, contact_attributes, contacts, demo_media, flow_defs, inbox, messaging_profile,
               moderation, payments, segments, sequences, words)
from .config import Account, Limits, Secrets
from .event_hooks import EventSender
from .flow import Engine
from .flow_spec import message_postbacks
from .meta import Graph, Result
from .store import Store
from .worker import Worker

IG_USER_ID = "10000000000000001"
DAY = 86400.0

PEOPLE = (
    ("maya.bakes", "Maya"), ("leo_runs", "Leo"), ("studio.nord", "Nora"), ("jonas.frame", "Jonas"),
    ("ada.makes", "Ada"), ("kai.surf", "Kai"), ("little.oven", "Ines"), ("tomas.lens", "Tomas"),
    ("yuki.paper", "Yuki"), ("rosa.garden", "Rosa"), ("ben.codes", "Ben"), ("clay.and.co", "Clara"),
    ("noah.trails", "Noah"), ("mila.yoga", "Mila"), ("otto.coffee", "Otto"), ("lena.knits", "Lena"),
    ("sam.pedals", "Sam"), ("vera.ink", "Vera"), ("hugo.films", "Hugo"), ("iris.home", "Iris"),
    ("paul.bread", "Paul"), ("zoe.travels", "Zoe"), ("max.lifts", "Max"), ("ella.plants", "Ella"),
)

TEXT = {
    "en": {
        "word": "guide", "price": "price", "guide_flow": "Guide from a comment", "price_flow": "Price request",
        "welcome_flow": "First message", "get": "Send it to me", "open": "Open the guide",
        "hello": ("Hi {{contact.username}}! Your guide is ready, tap the button below.",
                  "Hey {{contact.username}}, thanks for the comment. Shall I send the guide here?",
                  "Glad you asked, {{contact.username}}! Tap the button and the guide is yours."),
        "public": "Just sent it to your DMs. If nothing arrived, message me the word “guide”.",
        "material": "Here is the guide: 12 pages, about ten minutes to read.",
        "client": "Welcome back! I will reply personally with a price for you.",
        "new": "Prices start at $90. What would you like to do first?", "book": "Book a call",
        "site": "See examples", "booked": "Great, I will write to you here today to agree on a time.",
        "welcome": "Hi! Write “guide” for the free guide or “price” to ask about working together.",
        "tags": (("guide", "Got the guide"), ("lead", "Lead"), ("client", "Client")),
        "fields": (("budget", "Budget", "number", []), ("city", "City", "text", []),
                   ("stage", "Stage", "enum", ["new", "talking", "won"])),
        "cities": ("Lisbon", "Berlin", "Austin", "Oslo"),
        "stop_words": ["casino", "easy money"],
        "spam": ("Best CASINO of the year, come in!", "Easy money without leaving home, ask me how",
                 "Hi! I sell followers, telegram @fast_followers"),
        "comments": ("guide", "Guide please!", "guide 🙏", "I want the guide"),
        "asks": ("price", "What is the price?", "price for a small studio?"),
        "talk": ("Can we do Thursday?", "Do you also work with small shops?", "That helped a lot, thank you!"),
        "reply": "Yes, Thursday works. Does 3 pm suit you?", "note": "Prefers short calls, afternoon only.",
        "product": "Consultation", "segment": "Warm leads", "sequence": "After the guide",
        "steps": ("Did you get a chance to open the guide?", "One more idea that did not fit into the guide."),
        "cast": "New lesson is out", "cast_text": "The new lesson is out today. Want to take a look?",
        "cast_button": "Watch",
        "audit": "audit", "audit_flow": "Free profile audit",
        "topic": "I look through one thing for free and send you my notes. What should I start with?",
        "topics": ("My profile", "My reels"),
        "offers": (("Three reels", "I watch your last three reels and tell you what to change", "Choose this"),
                   ("One script", "I rewrite the script of one reel for you", "Choose this")),
        "offer_link": "See an example",
        "email": "Which email should I send my notes to?",
        "email_retry": "I could not read that as an email. Please send only the address, like name@mail.com.",
        "thanks": "Got it, my notes will be in your inbox tomorrow. You already follow me, so I will add a bonus checklist.",
        "invite": "Got it, my notes will be in your inbox tomorrow. Followers also get a checklist. "
                  "Follow me and tap the button.",
        "check": "I follow you now", "later": "No problem. Write “audit” again when you have a minute.",
        "badmail": "maya at mail",
        "starters": ("How do I get the free guide?", "How much does it cost?"),
        "menu": ("Free guide", "Prices", "My website"),
        "editor": "Anna", "helper": "AI assistant",
    },
    "ru": {
        "word": "гайд", "price": "цена", "guide_flow": "Гайд из комментария", "price_flow": "Запрос цены",
        "welcome_flow": "Первое сообщение", "get": "Получить", "open": "Открыть гайд",
        "hello": ("Привет, {{contact.username}}! Гайд готов, нажми на кнопку ниже.",
                  "{{contact.username}}, спасибо за комментарий! Прислать гайд сюда?",
                  "Рад, что тебе интересно, {{contact.username}}! Нажми на кнопку, и гайд твой."),
        "public": "Я отправил гайд тебе в директ. Если он не пришёл, напиши мне туда слово «гайд».",
        "material": "Вот твой гайд. В нём 12 страниц, читать минут десять.",
        "client": "С возвращением! Я сам напишу тебе и назову цену.",
        "new": "Работа стоит от 9 000 ₽. С чего хочешь начать?", "book": "Созвониться",
        "site": "Посмотреть примеры", "booked": "Отлично, я напишу тебе сегодня, и мы выберем время.",
        "welcome": "Привет! Напиши «гайд», и я пришлю бесплатный гайд, или «цена», если хочешь поработать вместе.",
        "tags": (("guide", "Получил гайд"), ("lead", "Заявка"), ("client", "Клиент")),
        "fields": (("budget", "Бюджет", "number", []), ("city", "Город", "text", []),
                   ("stage", "Этап", "enum", ["Новая заявка", "Обсуждаем", "Купил"])),
        "cities": ("Казань", "Москва", "Тбилиси", "Алматы"),
        "stop_words": ["казино", "лёгкие деньги"],
        "spam": ("Лучшее КАЗИНО года, заходи!", "Легкие деньги, не выходя из дома, спроси меня как",
                 "Привет! Продаю подписчиков, телеграм @fast_followers"),
        "comments": ("гайд", "Гайд, пожалуйста!", "гайд 🙏", "Хочу гайд"),
        "asks": ("цена", "Какая цена?", "цена для маленькой студии?"),
        "talk": ("Можем созвониться в четверг?", "А с маленькими магазинами вы работаете?", "Очень помогло, спасибо!"),
        "reply": "Да, в четверг могу. Тебе удобно в три часа?", "note": "Любит короткие созвоны, только после обеда.",
        "product": "Консультация", "segment": "Тёплые заявки", "sequence": "После гайда",
        "steps": ("Получилось открыть гайд?", "Есть ещё одна мысль, которая не влезла в гайд."),
        "cast": "Вышел новый урок", "cast_text": "Сегодня вышел новый урок. Хочешь посмотреть?",
        "cast_button": "Смотреть",
        "audit": "разбор", "audit_flow": "Бесплатный разбор профиля",
        "topic": "Я бесплатно посмотрю что-то одно и пришлю тебе свои заметки. С чего мне начать?",
        "topics": ("Мой профиль", "Мои рилсы"),
        "offers": (("Три рилса", "Посмотрю три твоих последних рилса и скажу, что в них поменять", "Выбрать"),
                   ("Один сценарий", "Перепишу для тебя сценарий одного рилса", "Выбрать")),
        "offer_link": "Посмотреть пример",
        "email": "На какую почту тебе прислать заметки?",
        "email_retry": "Не получилось разобрать адрес. Пришли, пожалуйста, только почту, например name@mail.ru.",
        "thanks": "Спасибо, завтра заметки будут у тебя на почте. Я вижу твою подписку, поэтому добавлю чек-лист.",
        "invite": "Спасибо, завтра заметки будут у тебя на почте. Подписчикам я ещё присылаю чек-лист. "
                  "Подпишись и нажми на кнопку.",
        "check": "Подписка есть", "later": "Ничего страшного. Когда будет минутка, напиши мне «разбор» ещё раз.",
        "badmail": "майя собака мейл",
        "starters": ("Как получить бесплатный гайд?", "Сколько стоит работа с тобой?"),
        "menu": ("Бесплатный гайд", "Цены", "Мой сайт"),
        "editor": "Аня", "helper": "ИИ-помощник",
    },
}


WORDS = {
    "en": {
        "openers": (
            "Hi {name}!", "Hey {name}!", "Hello {name}!", "{name}, hi!", "{name}, hello!", "Good to see you, {name}!",
            "Thanks for the comment, {name}!", "Glad you asked, {name}!", "Nice to meet you, {name}!",
            "{name}, thanks for writing!", "Hi there, {name}!", "Hey there, {name}!", "{name}, you are quick!",
            "Great to hear from you, {name}!", "Welcome, {name}!", "{name}, good timing!", "Happy to help, {name}!",
            "{name}, here I am!", "Oh, hi {name}!", "Thank you, {name}!"),
        "leads": ("Done!", "Sent!", "Check your Direct!", "It is on its way!", "Just sent it!", "Look in your messages!",
                  "All yours!", "I wrote to you!", "You have got mail!", "It is waiting for you!", "Delivered!",
                  "Answered in private!"),
        "greeting": "{opener} The {thing} is ready. Tap the button and I will send it right here.",
        "reply": "{lead} If you do not see it, write “{word}” to me in Direct.",
        "follow": "I do not see you among my followers yet. Follow me and tap the button, and the {thing} is yours.",
        "material": "Here is the {thing}. Save it so that you do not lose it.",
        "button": "Send it to me", "recheck": "I follow you now",
        "words": {
            "checklist": ("checklist", ("checklist", "check list"), "checklist", (("Open the checklist", "checklist"),)),
            "template": ("template", ("template", "templates"), "template",
                         (("Get the template", "template"), ("How to use it", "template-video"))),
            "preset": ("preset", ("preset", "presets"), "preset", (("Download the preset", "preset"),)),
        },
        "new_greeting": "Hi {name}! I have updated the checklist. Tap the button and take the new one.",
        "new_material": "Here is the new checklist. Now it has a page about covers.",
        "new_buttons": (("Open the checklist", "checklist-2"), ("Watch the lesson", "lesson")),
        "unfinished": ("webinar", "webinar", "Hi {name}! The webinar starts soon. Tap the button to save your seat."),
    },
    "ru": {
        "openers": (
            "Привет, {name}!", "{name}, привет!", "Приветствую, {name}!", "{name}, приветствую!", "Добрый день, {name}!",
            "{name}, добрый день!", "Спасибо за комментарий, {name}!", "{name}, спасибо за комментарий!", "Хей, {name}!",
            "{name}, хей!", "Привет-привет, {name}!", "{name}, рад тебе!", "Отлично, {name}!", "{name}, отличный выбор!",
            "Здравствуй, {name}!", "{name}, здравствуй!", "{name}, я уже здесь!", "О, {name}, привет!",
            "{name}, как хорошо, что ты здесь!", "Ура, {name}!"),
        "leads": ("Отправил в директ.", "Готово, загляни в директ.", "Написал тебе в директ.", "Проверь директ.",
                  "Всё уже в директе.", "Лови сообщение в директе.", "Ответил тебе лично.", "Прислал в личные сообщения.",
                  "Загляни в сообщения.", "Отправил, смотри директ.", "Сделано, письмо в директе.", "Уже у тебя в директе."),
        "greeting": "{opener} Твой {thing} уже готов. Нажми на кнопку, и я пришлю его прямо сюда.",
        "reply": "{lead} Если сообщения нет, напиши мне в директ слово «{word}».",
        "follow": "Пока не вижу тебя среди подписчиков. Подпишись, нажми на кнопку, и {thing} будет у тебя.",
        "material": "Держи {thing}. Сохрани, чтобы не потерять.",
        "button": "Получить", "recheck": "Подписка есть",
        "words": {
            "checklist": ("cheklist", ("чеклист", "чек лист"), "чек-лист", (("Открыть чек-лист", "checklist"),)),
            "template": ("shablon", ("шаблон", "шаблоны"), "шаблон",
                         (("Забрать шаблон", "template"), ("Как пользоваться", "template-video"))),
            "preset": ("preset", ("пресет", "пресеты"), "пресет", (("Скачать пресет", "preset"),)),
        },
        "new_greeting": "Привет, {name}! Я обновил чек-лист. Нажми на кнопку и забери новый.",
        "new_material": "Держи новый чек-лист. В нём появилась страница про обложки.",
        "new_buttons": (("Открыть чек-лист", "checklist-2"), ("Посмотреть урок", "lesson")),
        "unfinished": ("vebinar", "вебинар", "Привет, {name}! Скоро вебинар. Нажми на кнопку, и я запишу тебя."),
    },
}


class DemoGraph(Graph):
    """Accepts every call locally and never opens a socket."""

    lang = "en"

    def _call(self, method: str, path: str, *, params: dict | None = None, body: dict | None = None) -> Result:
        if method == "GET" and path.endswith("/media") and "caption" in params["fields"]:
            return Result("ok", 200, data=demo_media.page(params, lang=self.lang, now=time.time()))
        if method == "GET":
            follows = not (path.isdigit() and int(path) % 3 == 1)          # a third of the people do not follow yet
            return Result("ok", 200, data={"id": self.ig, "data": [], "is_user_follow_business": follows})
        return Result("ok", 200, data={"id": "demo", "message_id": "demo"})


class _Clock:
    """Virtual while the history is replayed, then hands over to the wall clock."""

    def __init__(self, at: float):
        self.at: float | None = at

    def __call__(self) -> float:
        return time.time() if self.at is None else self.at

    def sleep(self, seconds: float) -> None:
        if self.at is None:
            time.sleep(seconds)
        else:
            self.at += seconds


def _text(text: str, *buttons: dict) -> list[dict]:
    blocks: list[dict] = [{"type": "text", "text": text}]
    if buttons:
        blocks.append({"type": "buttons", "buttons": list(buttons)})
    return blocks


def demo_flows(lang: str) -> list[dict[str, Any]]:
    t = TEXT[lang]
    nodes: dict[str, Any] = {
        "start": {"type": "start", "next": "pick", "ui": {"x": 0, "y": 220}},
        "pick": {"type": "randomizer", "variants": [
            {"weight": 1, "next": f"hello_{i + 1}"} for i in range(3)], "ui": {"x": 340, "y": 220}},
        "public": {"type": "message", "delivery": "comment_reply", "when": {"source": "comment"},
                   "blocks": _text(t["public"]), "ui": {"x": 1060, "y": -60}},
        "wait": {"type": "delay", "seconds": 5, "next": "material", "ui": {"x": 1060, "y": 260}},
        "material": {"type": "message", "blocks": _text(t["material"], {
            "id": "open", "type": "url", "title": t["open"], "url": "https://example.com/guide"}),
            "next": "mark", "ui": {"x": 1400, "y": 220}},
        "mark": {"type": "action", "actions": [
            {"type": "add_tag", "tag": "guide"}, {"type": "subscribe_sequence", "sequence": "after-guide"}],
            "next": "end", "ui": {"x": 1760, "y": 240}},
        "end": {"type": "end", "ui": {"x": 2100, "y": 260}},
    }
    for i, hello in enumerate(t["hello"]):
        nodes[f"hello_{i + 1}"] = {
            "type": "message", "next": "public", "ui": {"x": 700, "y": -60 + 280 * i},
            "blocks": _text(hello, {"id": "get", "type": "postback", "title": t["get"], "next": "wait"})}
    guide = {
        "schema": 1, "id": "guide", "name": t["guide_flow"], "entry": "start", "variables": {}, "triggers": [
            {"id": "comment", "type": "comment_keyword",
             "match": {"whole_word": [t["word"]], "first_comment_per_user_per_post": True}},
            {"id": "dm", "type": "dm_keyword", "match": {"whole_word": [t["word"]], "cooldown_s": 600}}],
        "nodes": nodes}
    price = {
        "schema": 1, "id": "price", "name": t["price_flow"], "entry": "start", "variables": {}, "triggers": [
            {"id": "dm", "type": "dm_keyword", "match": {"whole_word": [t["price"]], "cooldown_s": 600}},
            # https://ig.me/m/<username>?ref=site
            {"id": "link", "type": "ref_link", "match": {"ref": ["site"]}}],
        "nodes": {
            "start": {"type": "start", "next": "known", "ui": {"x": 0, "y": 160}},
            "known": {"type": "condition", "branches": [
                {"when": {"field": "contact.tags", "op": "contains", "value": "client"}, "next": "client"}],
                "else": "offer", "ui": {"x": 340, "y": 140}},
            "client": {"type": "message", "blocks": _text(t["client"]), "next": "tell", "ui": {"x": 700, "y": -20}},
            "offer": {"type": "message", "blocks": _text(
                t["new"], {"id": "book", "type": "postback", "title": t["book"], "next": "lead"},
                {"id": "site", "type": "url", "title": t["site"], "url": "https://example.com/work"}),
                "ui": {"x": 700, "y": 240}},
            "lead": {"type": "action", "actions": [
                {"type": "add_tag", "tag": "lead"}, {"type": "set_field", "field": "stage", "value": t["fields"][2][3][0]}],
                "next": "booked", "ui": {"x": 1060, "y": 260}},
            "booked": {"type": "message", "blocks": _text(t["booked"]), "next": "tell", "ui": {"x": 1400, "y": 240}},
            "tell": {"type": "action", "actions": [{"type": "notify_admin", "text": t["price_flow"]}],
                     "next": "end", "ui": {"x": 1740, "y": 120}},
            "end": {"type": "end", "ui": {"x": 2080, "y": 140}}}}
    welcome = {
        "schema": 1, "id": "welcome", "name": t["welcome_flow"], "entry": "start", "variables": {},
        "triggers": [{"id": "first", "type": "welcome"}],
        "nodes": {
            "start": {"type": "start", "next": "hello", "ui": {"x": 0, "y": 0}},
            "hello": {"type": "message", "blocks": _text(t["welcome"]), "next": "end", "ui": {"x": 340, "y": -20}},
            "end": {"type": "end", "ui": {"x": 700, "y": 0}}}}
    site, reels = t["topics"]
    audit = {
        "schema": 1, "id": "audit", "name": t["audit_flow"], "entry": "start", "variables": {}, "triggers": [
            {"id": "dm", "type": "dm_keyword", "match": {"whole_word": [t["audit"]], "cooldown_s": 600}}],
        "nodes": {
            "start": {"type": "start", "next": "topic", "ui": {"x": 0, "y": 260}},
            "topic": {"type": "message", "blocks": [
                {"type": "text", "text": t["topic"]},
                {"type": "image", "url": "https://example.com/demo/audit.webp"},
                {"type": "quick_replies", "replies": [
                    {"id": "profile", "title": site, "next": "email"},
                    {"id": "reels", "title": reels, "next": "offers"}]}], "ui": {"x": 360, "y": 220}},
            "offers": {"type": "message", "blocks": [{"type": "cards", "cards": [
                {"title": title, "subtitle": subtitle, "image_url": f"https://example.com/demo/offer-{i + 1}.webp", "buttons": [
                    {"id": f"offer_{i + 1}", "type": "postback", "title": button, "next": "email"},
                    {"id": f"example_{i + 1}", "type": "url", "title": t["offer_link"],
                     "url": f"https://example.com/offer-{i + 1}"}]}
                for i, (title, subtitle, button) in enumerate(t["offers"])]}], "ui": {"x": 720, "y": 480}},
            "email": {"type": "question", "text": t["email"], "retry_text": t["email_retry"],
                      "save_to": "contact.email", "format": "email", "max_retries": 2, "timeout_s": 3600,
                      "next": "lead", "else": "later", "ui": {"x": 1080, "y": 220}},
            "lead": {"type": "action", "actions": [{"type": "add_tag", "tag": "lead"}], "next": "follows",
                     "ui": {"x": 1440, "y": 140}},
            "follows": {"type": "condition", "branches": [
                {"when": {"field": "contact.is_follower", "op": "is_true"}, "next": "thanks"}],
                "else": "invite", "ui": {"x": 1800, "y": 140}},
            "thanks": {"type": "message", "blocks": _text(t["thanks"]), "next": "end", "ui": {"x": 2160, "y": 0}},
            "invite": {"type": "message", "blocks": _text(t["invite"], {
                "id": "check", "type": "postback", "title": t["check"], "next": "follows"}),
                "ui": {"x": 2160, "y": 280}},
            "later": {"type": "message", "blocks": _text(t["later"]), "next": "end", "ui": {"x": 1440, "y": 440}},
            "end": {"type": "end", "ui": {"x": 2520, "y": 160}}}}
    return [guide, price, welcome, audit]


def demo_profile(lang: str) -> dict[str, Any]:
    """Two conversation starters and a small menu in the chat."""
    t = TEXT[lang]
    guide, price, site = t["menu"]
    return {"starters": [{"question": question, "flow_id": flow} for question, flow in zip(t["starters"], ("guide", "price"))],
            "menu": [{"type": "flow", "title": guide, "flow_id": "guide"},
                     {"type": "flow", "title": price, "flow_id": "price"},
                     {"type": "url", "title": site, "url": "https://example.com/"}]}


def demo_word(lang: str, name: str) -> dict[str, Any]:
    """A code word that passes the strict rules: every text is its own and names the thing of this word."""
    t = WORDS[lang]
    key, spellings, thing, buttons = t["words"][name]
    return {
        "key": key, "aliases": list(spellings),
        "greetings": [t["greeting"].format(opener=opener, thing=thing) for opener in t["openers"]],
        "greeting_button": t["button"], "not_subscribed": t["follow"].format(thing=thing), "recheck_button": t["recheck"],
        "material": t["material"].format(thing=thing),
        "material_buttons": [{"title": title, "url": f"https://example.com/{path}"} for title, path in buttons],
        "comment_replies": [t["reply"].format(lead=lead, word=spellings[0]) for lead in t["leads"]],
    }


def _code_words(store: Store, feed: Callable[[dict], None], settle: Callable[[float], None], clock: _Clock,
                *, lang: str, end: float) -> None:
    """Three published code words people have used, a change to one prepared by an agent, and a word not finished."""
    number = 0
    for age, (name, people) in enumerate((("checklist", 17), ("template", 11), ("preset", 6))):
        spec = demo_word(lang, name)
        words.add(store, spec, now=end - (2 * age + 1) * DAY)
        for n in range(people):
            number += 1
            person = (n + 5 * age) % len(PEOPLE)
            contact = str(20000000000000000 + person)
            feed(_comment(contact, PEOPLE[person][0], spec["aliases"][0], 5000 + number, clock(),
                          media=f"demo-word-{number}"))
            settle(20)
            flow = store.q1("SELECT f.id, f.nonce FROM flows f JOIN words w ON w.id=f.word_id "
                            "WHERE f.igsid=? AND w.key=?", (contact, spec["key"]))
            if flow is not None and n % 4 != 3:
                feed(_direct(contact, number, clock(), postback={
                    "mid": f"demo-word-press-{number}", "title": spec["greeting_button"],
                    "payload": f"dmtrigger:{flow['id']}:g:{flow['nonce']}"}))
                settle(30)
    words.set_active(store, demo_word(lang, "preset")["key"], False)
    changed = demo_word(lang, "checklist")
    live = words.get(store, changed["key"])["revision"]
    changed["greetings"][0] = WORDS[lang]["new_greeting"]
    changed["material"] = WORDS[lang]["new_material"]
    changed["material_buttons"] = [{"title": title, "url": f"https://example.com/{path}"}
                                   for title, path in WORDS[lang]["new_buttons"]]
    words.save_draft(store, changed["key"], changed, None, live, agent="Claude", now=end - 2 * 3600)
    key, word, hello = WORDS[lang]["unfinished"]
    words.save_draft(store, key, {"key": key, "aliases": [word], "greetings": [hello],
                                  "greeting_button": WORDS[lang]["button"]}, None, None, agent=None, now=end - 5 * 3600)


def _comment(contact: str, username: str, text: str, n: int, at: float, *, media: str | None = None) -> dict:
    return {"object": "instagram", "entry": [{"id": IG_USER_ID, "time": int(at), "changes": [
        {"field": "comments", "value": {
            "from": {"id": contact, "username": username}, "id": f"demo-comment-{n}", "text": text,
            "media": {"id": media or f"demo-media-{n % 4}", "media_product_type": "REELS"}}}]}]}


def _direct(contact: str, n: int, at: float, **content: Any) -> dict:
    return {"object": "instagram", "entry": [{"id": IG_USER_ID, "time": int(at * 1000), "messaging": [
        {"sender": {"id": contact}, "recipient": {"id": IG_USER_ID}, "timestamp": int(at * 1000), **content}]}]}


def seed(store: Store, engine: Engine, worker: Worker, clock: _Clock, *, lang: str) -> None:
    """Replay a week of traffic through the public code paths. Ends at the current wall-clock time."""
    t = TEXT[lang]
    rng = random.Random(11)
    end = time.time()
    counter = 0

    def settle(seconds: float = 0) -> None:
        # Bounded: every tick either does work or ends the loop.
        for _ in range(400):
            if not worker.tick():
                break
        if seconds:
            clock.sleep(seconds)
            settle()

    def feed(envelope: dict) -> None:
        engine.ingest(json.dumps(envelope, ensure_ascii=False).encode("utf-8"))
        settle()

    def press(contact: str, button: str, *, quick_reply: bool = False) -> None:
        nonlocal counter
        row = store.q1(
            "SELECT b.run_id, b.node_id, b.nonce, v.spec FROM run_buttons b JOIN flow_runs r ON r.id=b.run_id "
            "JOIN flow_versions v ON v.flow_id=r.flow_id AND v.version=r.flow_version "
            "WHERE r.contact_id=? AND b.button_id=? AND b.consumed_at IS NULL ORDER BY r.id DESC LIMIT 1",
            (contact, button))
        if row is None:
            return
        counter += 1
        mid, payload = f"demo-press-{counter}", f"dmtrigger2:{row['run_id']}:{row['node_id']}:{row['nonce']}"
        node = json.loads(row["spec"])["nodes"][row["node_id"]]
        title = next(entry["title"] for _, entry in message_postbacks(node) if entry["id"] == button)
        if quick_reply:
            feed(_direct(contact, counter, clock(), message={
                "mid": mid, "text": title, "quick_reply": {"payload": payload}}))
        else:
            feed(_direct(contact, counter, clock(), postback={"mid": mid, "title": title, "payload": payload}))
        settle(8)

    def type_dm(contact: str, text: str) -> None:
        nonlocal counter
        counter += 1
        feed(_direct(contact, counter, clock(), message={"mid": f"demo-dm-{counter}", "text": text}))
        settle(20)

    def ask_for_audit(contact: str, username: str, step: int) -> None:
        """One person in the audit flow: by turns finishing it, mistyping the address, going silent."""
        type_dm(contact, t["audit"])
        if step % 2:
            press(contact, "reels", quick_reply=True)
            press(contact, f"offer_{1 + step // 2 % 2}")
        else:
            press(contact, "profile", quick_reply=True)
        if step % 4 == 3:
            return                                  # the question times out after an hour
        if step % 4 == 2:
            type_dm(contact, t["badmail"])
        type_dm(contact, f"{username.replace('.', '_')}@example.com")

    for key, name in t["tags"]:
        contact_attributes.save_tag(store, key, name, create=True)
    for key, name, kind, options in t["fields"]:
        contact_attributes.save_field(store, key, name, kind, options, create=True)
    sequences.save_sequence(store, {
        "key": "after-guide", "name": t["sequence"], "active": True,
        "steps": [{"delay_s": 3 * 3600 * (i + 1), "message": {"text": text}} for i, text in enumerate(t["steps"])],
    }, create=True)
    for spec in demo_flows(lang):
        flow_defs.save_flow(store, spec, create=True, now=clock())
        flow_defs.publish(store, spec["id"], now=clock())
    messaging_profile.save(store, demo_profile(lang))
    entries = {item["title"]: "dmtrigger3:" + item["id"] for item in messaging_profile.view(store)["menu"]}
    entries |= {item["question"]: "dmtrigger3:" + item["id"] for item in messaging_profile.view(store)["starters"]}

    def come_in(contact: str, step: int) -> None:
        """By turns through the link on the website, a starter and the menu; all of them ask about the price."""
        nonlocal counter
        counter += 1
        if step == 0:
            feed(_direct(contact, counter, clock(), referral={
                "ref": "site", "source": "SHORTLINKS", "type": "OPEN_THREAD"}))
        else:
            title = t["starters"][1] if step == 1 else t["menu"][1]
            feed(_direct(contact, counter, clock(), postback={
                "mid": f"demo-tap-{counter}", "title": title, "payload": entries[title]}))
        settle(20)

    _code_words(store, feed, settle, clock, lang=lang, end=end)
    visits = sorted((end - 6.9 * DAY + 6.88 * DAY * rng.random() ** 0.75, i) for i in range(len(PEOPLE) * 2))
    for n, (at, i) in enumerate(visits):
        person = i % len(PEOPLE)
        username, first_name = PEOPLE[person]
        contact = str(20000000000000000 + person)
        clock.at = max(clock(), at)
        counter += 1
        if i < len(PEOPLE) or n % 3:
            feed(_comment(contact, username, rng.choice(t["comments"]), counter, clock()))
            settle(20)
            if rng.random() < 0.8:
                press(contact, "get")
        else:
            feed(_direct(contact, counter, clock(), message={
                "mid": f"demo-dm-{counter}", "text": rng.choice(t["asks"])}))
            settle(20)
            if rng.random() < 0.6:
                press(contact, "book")
        if store.q1("SELECT 1 FROM contacts WHERE igsid=?", (contact,)):
            contacts.update_contact(store, contact, {"first_name": first_name}, now=clock())
            with store.tx() as c:
                contact_attributes.set_field(c, contact, "city", rng.choice(t["cities"]), now=clock())
                if person % 7 == 0:
                    contact_attributes.set_tag(c, contact, "client", present=True, now=clock())
                if person % 4:
                    contacts.set_consent(c, contact, "in", now=clock())
        if n % 6 == 4:
            ask_for_audit(contact, username, n // 6)
        if n % 6 == 1:
            come_in(contact, n // 6 % 3)
        if n > len(visits) - 6 and counter:
            counter += 1
            feed(_direct(contact, counter, clock(), message={
                "mid": f"demo-dm-{counter}", "text": t["talk"][n % len(t["talk"])]}))
            settle(5)

    clock.at = max(clock(), end)
    settle()
    moderation.save(store, {"mode": "dry", "words": t["stop_words"], "links": True}, now=clock())
    for n, (username, text) in enumerate(zip(("lucky.777", "work.from.home", "fast_followers"), t["spam"])):
        feed(_comment(str(20000000000000900 + n), username, text, 9000 + n, clock()))
    threads = inbox.list_threads(store, limit=50, offset=0)
    if threads:
        first = threads[0]["id"]
        inbox.add_note(store, first, t["note"], now=clock())
        try:
            inbox.manual_reply(store, first, t["reply"], request_id="demo-reply", now=clock())
        except ValueError:
            pass                                    # the person's 24-hour window may already be closed
        settle(5)
    segments.save_segment(store, "warm", t["segment"], {"tags": ["lead"]}, create=True)
    broadcasts.save_broadcast(store, {
        "name": t["cast"], "filters": {"optin": "in"},
        "message": {"text": t["cast_text"], "buttons": [
            {"title": t["cast_button"], "url": "https://example.com/lesson"}]}}, now=clock())
    _sell(store, t, now=clock())
    _agent_draft(store, lang, now=clock())
    _journal(store, t, now=clock())


def _journal(store: Store, t: dict, *, now: float) -> None:
    """Who changed what lately. The demo saves past the routes and the admin socket, which write the journal."""
    owner, server = ("demo", "owner", None), ("server", "server", None)
    editor, helper = ((name, role, api_tokens.create_token(store, name, [scope], now=now - 6 * DAY)["record"]["id"])
                      for name, role, scope in ((t["editor"], "editor", "write"), (t["helper"], "agent", "draft")))
    # ago, who, action, object, how many saves in a row
    for ago, (name, role, key_id), action, changed, times in (
            (6 * DAY, server, "key.create", editor[2], 1), (6 * DAY - 300, owner, "key.create", helper[2], 1),
            (3 * DAY, editor, "contacts", None, 1), (DAY + 7200, editor, "broadcast", None, 1),
            (DAY + 3600, editor, "flow.save", "price", 4), (DAY + 900, owner, "flow.publish", "price", 1),
            (5400, helper, "flow.save", "welcome", 2), (1200, owner, "settings", None, 1)):
        for n in range(times):
            audit.record(store, key_id=key_id, name=name, role=role, issuer=None, action=action,
                         object=None if changed is None else str(changed), now=now - ago + 60 * n)


def _agent_draft(store: Store, lang: str, *, now: float) -> None:
    """A change of the live price flow that an AI agent has prepared and a person has not published yet."""
    word, text, button, done = {
        "en": ("cost", "Prices start at $90. Here is the full list, or we can talk it through on a call.", "Price list",
               "Great, I will write to you within an hour to agree on a time."),
        "ru": ("стоимость", "Работа стоит от 9 000 ₽. Вот все цены, а если хотите, обсудим их на созвоне.", "Все цены",
               "Отлично, я напишу вам в течение часа, и мы выберем время."),
    }[lang]
    flow = flow_defs.get_flow(store, "price")
    spec = flow["draft"]
    spec["triggers"][0]["match"]["whole_word"].append(word)
    spec["nodes"]["offer"]["blocks"] = _text(
        text, {"id": "book", "type": "postback", "title": TEXT[lang]["book"], "next": "lead"},
        {"id": "site", "type": "url", "title": button, "url": "https://example.com/prices"})
    spec["nodes"]["booked"]["blocks"] = _text(done)
    spec["nodes"]["lead"]["actions"].append({"type": "add_tag", "tag": "guide"})
    flow_defs.save_flow(store, spec, create=False, now=now - 2400, revision=flow["revision"], agent="Claude Code")


def _sell(store: Store, t: dict, *, now: float) -> None:
    """A product and the payments of a few people. In a rehearsal flows open no orders, so they are opened here."""
    payments.save_product(store, {
        "id": "consultation", "title": t["product"], "provider": "stripe", "tag": "client",
        "link": "https://buy.stripe.com/demo", "amount": "49.00", "currency": "USD"}, create=True, now=now)
    runs = store.q("SELECT MAX(id) id, contact_id FROM flow_runs GROUP BY contact_id ORDER BY contact_id LIMIT 6")
    with store.tx() as c:
        for n, run in enumerate(runs):
            at = now - (6 - n) * 7 * 3600
            link = payments.open_order(c, "consultation", contact_id=run["contact_id"], run_id=run["id"],
                                       flow_id="guide", node_id="offer", button_id="pay", now=at)
            if n < 4:
                order = link.partition("client_reference_id=")[2]
                notice = payments.Notice(order, f"cs_demo_{n}", Decimal("49" if n else "39"), "USD")
                payments.settle(c, "stripe", notice, now=at + 900)
                if n == 3:                                  # and somebody pays twice
                    payments.settle(c, "stripe", replace(notice, payment_id="cs_demo_again"), now=at + 960)


class _DemoReceiver:
    """Takes every test event of the demo; nothing leaves the computer."""

    def request(self, *_args, **_kwargs) -> None:
        return None


def run(*, host: str = "127.0.0.1", port: int = 8702, lang: str = "en", static_dir: Path | None = None,
        out: Callable[[str], None] = functools.partial(print, flush=True), stop: threading.Event | None = None) -> int:
    stop = stop or threading.Event()
    with tempfile.TemporaryDirectory(prefix="dmtrigger-demo-", ignore_cleanup_errors=True) as tmp:
        root = Path(tmp)
        clock = _Clock(time.time() - 7 * DAY)
        account = Account(name="demo", username="demo", ig_user_id=IG_USER_ID, app_id="1", state_dir=root,
                          runtime_dir=root, dry_run=True, limits=Limits(sends_min_gap_s=0, reconcile_every_s=0))
        secrets = Secrets(access_token="demo", app_secret="demo", verify_token="demo")
        store = Store(root / "demo.db", clock=clock)
        try:
            graph = DemoGraph(account, secrets)
            graph.lang = lang
            engine = Engine(account, store, graph, clock=clock)
            worker = Worker(engine, clock=clock, sleep=clock.sleep)
            out("Preparing a week of demo conversations...")
            seed(store, engine, worker, clock, lang=lang)
            clock.at = None
            from .api_accounts import account_routes, closing
            from .api_channel import channel_routes, describe
            from .api_faces import Faces
            from .api_media import MediaFeed
            from .cli import _control_routes
            from .connection import Connection
            connection = Connection(account, secrets, store, clock=clock)
            # An address of the examples: nobody can pay in the demo.
            shop = payments.Payments(store, {"stripe": "demo"}, "https://bot.example.com", worker.wake.set)
            faces = Faces(graph, store)
            server = api.make_server(host, port, store=store, wake=worker.wake.set, static_dir=static_dir,
                                     routes=_control_routes(connection, MediaFeed(graph, store),
                                                            channel_routes(account, graph, connection=False),
                                                            lambda: describe(account, graph), payments=shop,
                                                            accounts=account_routes(lambda: account, graph,
                                                                                    secrets.panel_secret, faces.account),
                                                            tell=closing(lambda: account, secrets.panel_secret),
                                                            control=lambda: server.server_address,
                                                            faces=faces))
            server.demo = True          # the panel takes the key out of the link below only from a demo
            token = api_tokens.create_token(store, "demo", ["admin"], now=time.time())["token"]
            sender = EventSender(store, lambda: account, dry_run=True, connect=lambda url: _DemoReceiver())
            threads = [threading.Thread(target=worker.run, name="worker", daemon=True),
                       threading.Thread(target=sender.run, name="events", daemon=True),
                       threading.Thread(target=server.serve_forever, name="control", daemon=True)]
            for thread in threads:
                thread.start()
            # The fragment stays in the browser: it is never sent to the server or written to its logs.
            shown = "127.0.0.1" if host == "0.0.0.0" else host      # inside a container the panel listens everywhere
            out(f"Open http://{shown}:{server.server_address[1]}/#token={token}")
            out("This is a demo: nothing is sent to Instagram. Press Ctrl+C to stop.")
            try:
                while not stop.wait(0.5):
                    pass
            except KeyboardInterrupt:
                pass
            sender.stop.set()
            worker.stop.set()
            worker.wake.set()
            server.shutdown()
            for thread in threads:
                thread.join(timeout=10)
            server.server_close()
        finally:
            store.close()
    return 0
