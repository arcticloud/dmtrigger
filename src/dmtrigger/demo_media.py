"""Made-up posts for the demo, in the shape Meta answers with. The pictures lie in webui/public/demo."""
from __future__ import annotations

from datetime import datetime, timezone

from .api_media import bad_cursor

# (kind, picture, days ago, English, Russian)
_POSTS = (
    ("REELS", "post-typing", 1, "The guide is ready. Write “guide” in the comments and I will send it to you.",
     "Гайд готов. Напиши «гайд» в комментариях, и я пришлю его тебе."),
    ("REELS", "post-phone", 3, "Three openings that keep people watching past the first second",
     "Три начала, после которых рилс досматривают"),
    ("IMAGE", "post-cup", 6, "Monday plan: one big thing, two small ones, and coffee",
     "План на понедельник: одно большое дело, два маленьких и кофе"),
    ("CAROUSEL_ALBUM", "post-notes", 9, "What changed in 30 days of posting every day. Numbers are inside",
     "Что изменилось за 30 дней ежедневных постов. Цифры внутри"),
    ("REELS", "post-ring", 12, "How I film alone with one lamp and a phone", "Как я снимаю один, с телефоном и одной лампой"),
    ("IMAGE", "post-mic", 16, "A small update from the studio", "Небольшие новости из студии"),
    ("REELS", "post-walk", 21, "I turned off my phone for a weekend. Here is what happened",
     "Я выключил телефон на выходные. Рассказываю, что было"),
    ("CAROUSEL_ALBUM", "post-books", 25, "Five books about writing that I open again and again",
     "Пять книг о тексте, к которым я возвращаюсь"),
    ("REELS", "offer-1", 31, "Why your price should be on the page", "Почему цену стоит написать прямо на странице"),
    ("IMAGE", "post-phone", 38, "", ""),
    ("REELS", "post-tripod", 45, "A client asked for ten reels. I offered three", "Клиент просил десять рилсов. Я предложил три"),
    ("REELS", "audit", 53, "Free profile audit: write “audit” in direct messages",
     "Бесплатный разбор профиля: напиши мне «разбор» в директ"),
    ("CAROUSEL_ALBUM", "offer-2", 64, "Everything in my bag for a day of filming", "Что лежит в моей сумке в съёмочный день"),
    ("IMAGE", "post-walk", 77, "One year of this page. Thank you for being here", "Этой странице год. Спасибо, что вы здесь"),
)


def page(params: dict, *, lang: str, now: float) -> dict:
    after = params.get("after") or "0"
    if not after.isdecimal():
        raise bad_cursor()
    start, limit = int(after), int(params["limit"])
    posts = []
    for n, (kind, name, days, *captions) in list(enumerate(_POSTS))[start:start + limit]:
        picture = f"https://example.com/demo/{name}.webp"
        posts.append({
            "id": f"demo-media-{n}", "caption": captions[lang == "ru"],
            "media_type": "VIDEO" if kind == "REELS" else kind, "media_product_type": "REELS" if kind == "REELS" else "FEED",
            "thumbnail_url" if kind == "REELS" else "media_url": picture, "permalink": f"https://www.instagram.com/p/demo{n}/",
            "timestamp": datetime.fromtimestamp(now - days * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")})
    after = start + limit
    paging = {"cursors": {"after": str(after)}, **({"next": "https://example.com/"} if after < len(_POSTS) else {})}
    return {"data": posts, "paging": paging}
