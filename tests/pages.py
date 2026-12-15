"""Shared by lang_test.py and smoke_test.py: the public pages and the "no Serbian left on EN/RU" check."""
import re

# Words that only appear in Serbian interface text (place names like Barič are fine)
SERBIAN = re.compile(r"\b(Izgubljen|Nađen|Pošalji|Fotografij\w*|prijav\w*|sličnost|Obriši|Detalji|Traži|Vaše|životinj\w*|Pravila|Privatnost)\b")
HTML_LANG = {"sr": "sr-Latn", "en": "en", "ru": "ru"}
PAGES = ["/", "/browse?kind=found", "/browse?kind=lost", "/nova?kind=lost", "/nova?kind=found", "/pretraga",
         "/link", "/o-sajtu", "/privatnost", "/pravila", "/kontakt", "/kontakt?poslato=1", "/letak"]


def serbian_left(html):
    """Serbian interface words left in a page (scripts, data lists, attributes and links do not count)."""
    body = re.sub(r'<(script|datalist|svg)[^>]*>.*?</\1>', "", html, flags=re.S)
    body = re.sub(r'value="[^"]*"|placeholder="[^"]*"|href="[^"]*"|action="[^"]*"', "", body)
    return sorted(set(SERBIAN.findall(body)))
