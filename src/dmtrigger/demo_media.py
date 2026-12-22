"""Made-up posts for the demo, in the shape Meta answers with. The pictures are drawn here, nothing is downloaded."""
from __future__ import annotations

from datetime import datetime, timezone
from urllib.parse import quote

_SCENES = {
    "book": '<rect x="28" y="38" width="64" height="80" rx="4" fill="{a}"/><path d="M36 38v80" stroke="{b}" stroke-width="3"/>'
            '<path d="M48 60h32M48 70h32M48 80h20" stroke="{c}" stroke-width="4" stroke-linecap="round"/>',
    "cup": '<path d="M34 66h44v24a22 22 0 0 1-44 0z" fill="{a}"/><path d="M78 72h7a9 9 0 0 1 0 18h-8" fill="none" '
           'stroke="{a}" stroke-width="6"/><path d="M26 118h62" stroke="{c}" stroke-width="5" stroke-linecap="round"/>'
           '<path d="M48 54c-5-7 5-9 0-16M64 54c-5-7 5-9 0-16" fill="none" stroke="{c}" stroke-width="4" stroke-linecap="round"/>',
    "plant": '<path d="M60 92C60 62 40 56 30 54c0 20 12 34 30 38zM60 82c0-30 16-40 32-42 0 24-14 38-32 42z" fill="{a}"/>'
             '<path d="M60 98V66" stroke="{b}" stroke-width="4"/><path d="M42 96h36l-5 30H47z" fill="{c}"/>',
    "phone": '<rect x="36" y="26" width="48" height="98" rx="9" fill="{c}"/><rect x="41" y="33" width="38" height="84" rx="5" '
             'fill="{a}"/><path d="M54 62v26l20-13z" fill="{b}"/>',
    "hills": '<circle cx="84" cy="50" r="15" fill="{c}"/><path d="M0 116 38 64l28 34 18-20 36 38v34H0z" fill="{a}"/>',
    "chart": '<path d="M30 118V88h14v30zM53 118V70h14v48zM76 118V46h14v72z" fill="{a}"/>'
             '<path d="M22 120h76" stroke="{c}" stroke-width="4" stroke-linecap="round"/>',
    "camera": '<path d="M46 50l6-9h16l6 9z" fill="{c}"/><rect x="24" y="50" width="72" height="54" rx="9" fill="{a}"/>'
              '<circle cx="60" cy="77" r="17" fill="{b}"/><circle cx="60" cy="77" r="9" fill="{c}"/>',
}
_COLOURS = (("#e9dcc9", "#31504a", "#d9785b"), ("#28343d", "#e3b45c", "#e8e2d6"), ("#d5dfd6", "#3f6b57", "#e2a44d"),
            ("#dfd3e0", "#5b4470", "#d9785b"), ("#ecd0be", "#8d3f36", "#2f4858"))

# (kind, picture, days ago, English, Russian)
_POSTS = (
    ("REELS", "book", 1, "The guide is ready. Write “guide” in the comments and I will send it to you.",
     "Гайд готов. Напиши «гайд» в комментариях, и я пришлю его тебе."),
    ("REELS", "phone", 3, "Three openings that keep people watching past the first second",
     "Три начала, после которых рилс досматривают"),
    ("IMAGE", "cup", 6, "Monday plan: one big thing, two small ones, and coffee",
     "План на понедельник: одно большое дело, два маленьких и кофе"),
    ("CAROUSEL_ALBUM", "chart", 9, "What changed in 30 days of posting every day. Numbers are inside",
     "Что изменилось за 30 дней ежедневных постов. Цифры внутри"),
    ("REELS", "camera", 12, "How I film alone with one lamp and a phone", "Как я снимаю один, с телефоном и одной лампой"),
    ("IMAGE", "plant", 16, "A small update from the studio", "Небольшие новости из студии"),
    ("REELS", "hills", 21, "I turned off my phone for a weekend. Here is what happened",
     "Я выключил телефон на выходные. Рассказываю, что было"),
    ("CAROUSEL_ALBUM", "book", 25, "Five books about writing that I open again and again",
     "Пять книг о тексте, к которым я возвращаюсь"),
    ("REELS", "chart", 31, "Why your price should be on the page", "Почему цену стоит написать прямо на странице"),
    ("IMAGE", "phone", 38, "", ""),
    ("REELS", "cup", 45, "A client asked for ten reels. I offered three", "Клиент просил десять рилсов. Я предложил три"),
    ("REELS", "plant", 53, "Free profile audit: write “audit” in direct messages",
     "Бесплатный разбор профиля: напиши мне «разбор» в директ"),
    ("CAROUSEL_ALBUM", "camera", 64, "Everything in my bag for a day of filming", "Что лежит в моей сумке в съёмочный день"),
    ("IMAGE", "hills", 77, "One year of this page. Thank you for being here", "Этой странице год. Спасибо, что вы здесь"),
)


def _picture(scene: str, colours: tuple[str, str, str]) -> str:
    ground, main, accent = colours
    body = _SCENES[scene].format(a=main, b=ground, c=accent)
    return "data:image/svg+xml," + quote(
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 150"><rect width="120" height="150" fill="{ground}"/>{body}</svg>')


def page(params: dict, *, lang: str, now: float) -> dict:
    start, limit = int(params.get("after") or 0), int(params["limit"])
    posts = []
    for n, (kind, scene, days, *captions) in list(enumerate(_POSTS))[start:start + limit]:
        picture = _picture(scene, _COLOURS[n % len(_COLOURS)])
        posts.append({
            "id": f"demo-media-{n}", "caption": captions[lang == "ru"],
            "media_type": "VIDEO" if kind == "REELS" else kind, "media_product_type": "REELS" if kind == "REELS" else "FEED",
            "thumbnail_url" if kind == "REELS" else "media_url": picture, "permalink": f"https://www.instagram.com/p/demo{n}/",
            "timestamp": datetime.fromtimestamp(now - days * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")})
    after = start + limit
    paging = {"cursors": {"after": str(after)}, **({"next": "https://example.com/"} if after < len(_POSTS) else {})}
    return {"data": posts, "paging": paging}
