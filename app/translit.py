"""Serbian Cyrillic <-> Latin.

Serbs write in both scripts. The site is in Latin, so place names and pet names typed in Serbian Cyrillic are stored
in Latin ("Барич, Улица Цара Лазара" -> "Barič, Ulica Cara Lazara"): lists stay uniform and the same place does not
look like two. Cyrillic -> Latin is one letter to one (or two) and loses nothing.

Text with letters that Serbian does not have (Russian ы э ю я щ ь ъ й ё, Ukrainian і ї є ґ, Belarusian ў) is
someone writing Russian or Ukrainian: it is left as typed, since a Serbian transliteration would garble it.
"""
from __future__ import annotations

import re

_CYR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "ђ": "đ", "е": "e", "ж": "ž", "з": "z", "и": "i",
    "ј": "j", "к": "k", "л": "l", "љ": "lj", "м": "m", "н": "n", "њ": "nj", "о": "o", "п": "p", "р": "r",
    "с": "s", "т": "t", "ћ": "ć", "у": "u", "ф": "f", "х": "h", "ц": "c", "ч": "č", "џ": "dž", "ш": "š",
}
NOT_SERBIAN = set("ыэюящьъйёіїєґўЫЭЮЯЩЬЪЙЁІЇЄҐЎ")
_ANY_CYR = re.compile(r"[Ѐ-ӿ]")


def is_serbian_cyrillic(text: str) -> bool:
    return bool(text and _ANY_CYR.search(text)) and not (set(text) & NOT_SERBIAN)


def to_latin(text: str) -> str:
    """Serbian Cyrillic -> Latin; anything else (Latin, Russian, digits) is returned unchanged."""
    if not is_serbian_cyrillic(text):
        return text
    out = []
    for i, ch in enumerate(text):
        low = ch.lower()
        if low not in _CYR:
            out.append(ch)
            continue
        lat = _CYR[low]
        if ch != low:  # capital: "Љубиша" -> "Ljubiša", but "ЉУБИША" -> "LJUBIŠA"
            nxt = text[i + 1] if i + 1 < len(text) else ""
            prv = text[i - 1] if i else ""
            lat = lat.upper() if (nxt.isupper() or (not nxt.isalpha() and prv.isupper())) else lat.capitalize()
        out.append(lat)
    return "".join(out)


_LAT_DIGRAPHS = {"dž": "џ", "lj": "љ", "nj": "њ"}
_LAT = {v: k for k, v in _CYR.items() if len(v) == 1}


def to_cyrillic(text: str) -> str:
    """Latin -> Serbian Cyrillic, for the place suggestions shown while someone types in Cyrillic. Fine for place
    names; in general Latin "nj"/"lj"/"dž" is sometimes two letters (e.g. "nadživeti"), so do not use it on free text."""
    out, i = [], 0
    while i < len(text):
        two = text[i:i + 2]
        if two.lower() in _LAT_DIGRAPHS:
            cyr = _LAT_DIGRAPHS[two.lower()]
            out.append(cyr.upper() if two[0].isupper() else cyr)
            i += 2
            continue
        ch = text[i]
        cyr = _LAT.get(ch.lower())
        out.append((cyr.upper() if ch.isupper() else cyr) if cyr else ch)
        i += 1
    return "".join(out)
