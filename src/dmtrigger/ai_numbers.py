"""Prices, percentages and phone numbers in a text, in one form each, so that an answer of the model can be compared
with the owner's texts: "5 000 ₽", "5000 руб" and "5 тыс. рублей" are the same amount.

Times, dates and numbers without a currency are left alone, and so are amounts written in words.
"""
from __future__ import annotations

import re
from decimal import Decimal

# every pattern has a bound: the search tries it at each number of the text, and must not read the rest each time
_NUMBER = r"(?:\d{1,3}(?:[ .,']\d{3}){1,5}|\d{1,15})(?:[.,]\d{1,2})?(?!\d)"
# longer than any amount: compared as a phone number
_LONG = re.compile(r"(?<!\d)(?:\d{16,}|\d{1,3}(?:[ .,']\d{3}(?!\d)){6,})")
_SCALES = {r"тыс(?:\.|яч\w*)?|thousand": 1000, r"млн\.?|миллион\w*|million|mln": 10**6,
           r"млрд\.?|миллиард\w*|billion|bn": 10**9}
_LETTERS = {"[kк]": 1000, "m": 10**6}
_CURRENCIES = {
    "RUB": r"₽|руб(?:\.|л\w+)?|р\.?(?!-)|rub|rur|rou?bles?", "kopeck": r"коп(?:\.|е\w+)?",
    "USD": r"(?:us)?\$|usd|dollars?|bucks?|долл\w*|бакс(?:а|ов)?",
    "cent": r"¢|cents?|цент(?:а|ов)?", "EUR": r"€|eur|euros?|евро", "GBP": r"£|gbp|pounds?|фунт(?:а|ов)?",
    "KZT": r"₸|kzt|тенге|тг", "UAH": r"₴|uah|грн\.?|грив\w+", "BYN": r"byn", "UZS": r"uzs|сум(?:а|ов)?",
    "KGS": r"kgs|сом(?:а|ов)?", "GEL": r"₾|gel|лари", "AMD": r"֏|amd|драм(?:а|ов)?", "AZN": r"₼|azn|манат(?:а|ов)?",
    "TRY": r"₺|лир[аы]?|liras?",
    "ILS": r"₪|ils|shekels?|шекел\w+", "AED": r"aed|dirhams?|дирхам\w*", "INR": r"₹|inr|rupees?|руп\w+",
    "CNY": r"cny|rmb|yuan|юан\w+", "JPY": r"¥|jpy|yen|иен\w*", "PLN": r"zł|pln|злот\w+",
    "CHF": r"chf|francs?|франк\w*",
    "%": r"%|percent|per cent|процент\w*",
}
_SCALE, _LETTER = "|".join(_SCALES), "|".join(_LETTERS)
_SIGNS = r"(?:us)?\$|[₽€£₸₴₾֏₼₺₪₹¥¢%]"
_CODES = r"\b(?:руб|rub|usd|eur|gbp|kzt|uah|byn|uzs|kgs|gel|amd|azn|ils|aed|inr|cny|jpy|pln|chf)\b\.?"
_TO = r" ?(?:-|до|to) ?"                        # "from 300 to 500 rub": both ends are prices
_AFTER = re.compile(rf"(?<!\d)(?:(?P<low>{_NUMBER}){_TO})?(?P<number>{_NUMBER})\s*"
                    rf"(?:(?P<scale>{_SCALE}|{_LETTER})(?!\w)\s*)?"
                    rf"(?P<unit>{_SIGNS}|(?:{'|'.join(_CURRENCIES.values())})(?!\w))", re.I)
# a unit right after a number belongs to that number: "300 ₽ 2 days"; and "$5 к оплате" is no five thousand
_BEFORE = re.compile(rf"(?<!\d)(?<!\d )(?P<unit>{_SIGNS}|{_CODES})\s*(?:(?P<low>{_NUMBER}){_TO}(?:{_SIGNS})?\s*)?"
                     rf"(?P<number>{_NUMBER})(?: ?(?P<scale>(?<!\s)(?:{_LETTER})|{_SCALE})(?!\w))?", re.I)
_DASHES = re.compile("[\u2010-\u2015\u2212]")
_PHONE = re.compile(r"\+?\d(?:[ ().-]{0,3}\d){6,}")
_PHONE_DIGITS = 7
# what else has seven digits: 10.12.1999, 2026-12-10, 10.00-20.00, 2025-2026
_DATES = re.compile(r"(?<!\d)(?:(?:0?[1-9]|[12]\d|3[01])[.-](?:0?[1-9]|1[0-2])[.-](?:19|20)\d\d"
                    r"|(?:19|20)\d\d-(?:0[1-9]|1[0-2])-(?:0[1-9]|[12]\d|3[01])"
                    r"|(?:[01]?\d|2[0-4])\.[0-5]\d ?- ?(?:[01]?\d|2[0-4])\.[0-5]\d"
                    r"|(?:19|20)\d\d ?- ?(?:19|20)\d\d)(?!\d)")


def _value(number: str, scale: str | None) -> Decimal:
    whole = re.sub(r"(?<=\d)[ .,'](?=\d{3}(?!\d))", "", number).replace(",", ".")
    scales = (_SCALES | _LETTERS).items() if scale else ()
    factor = next((by for pattern, by in scales if re.fullmatch(pattern, scale, re.I)), 1)
    return (Decimal(whole) * factor).normalize()


def _amounts(match: re.Match) -> set[tuple]:
    unit = next(code for code, pattern in _CURRENCIES.items()
                if re.fullmatch(rf"(?:{pattern})\.?", match["unit"], re.I))
    return {(unit, _value(number, match["scale"])) for number in (match["low"], match["number"]) if number}


def numbers(text: str) -> set[tuple]:
    """`("RUB", 5000)`, `("%", 10)`, `("phone", "79991112233")` for everything of that kind in a visible text."""
    text = re.sub(r"\d", lambda digit: str(int(digit[0])), _DASHES.sub("-", text)).replace("\u2019", "'")
    found: set[tuple] = {("phone", re.sub(r"\D", "", match[0])) for match in _LONG.finditer(text)}
    text = _LONG.sub(";", text)
    for pattern in (_BEFORE, _AFTER):
        for match in pattern.finditer(text):
            found |= _amounts(match)
    rest = _AFTER.sub(";", _BEFORE.sub(";", text))
    for match in _PHONE.finditer(_DATES.sub(";", rest)):
        digits = re.sub(r"\D", "", match[0])
        # sizes and hours, "36 37 38 39", are no phone number; "06 12 34 56 78" is one
        if len(digits) >= _PHONE_DIGITS and (match[0][0] in "+0" or re.search(r"\d{3}", match[0])):
            found.add(("phone", "7" + digits[1:] if len(digits) == 11 and digits[0] == "8" else digits))
    return found
