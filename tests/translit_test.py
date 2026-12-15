"""Serbian Cyrillic <-> Latin (app/translit.py). Run: python tests/translit_test.py"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from translit import is_serbian_cyrillic, to_cyrillic, to_latin  # noqa: E402

cases = {
    "Барич, Улица Цара Лазара 5": "Barič, Ulica Cara Lazara 5",
    "Забрежје": "Zabrežje",
    "Бело Поље": "Belo Polje",
    "Мислођин": "Mislođin",
    "Љубиша": "Ljubiša",
    "ЉУБИША": "LJUBIŠA",
    "Џеки": "Džeki",
    "Жућа": "Žuća",
    "Њушка": "Njuška",
    "Обреновац, код школе": "Obrenovac, kod škole",
    # left alone
    "Barič, centar": "Barič, centar",
    "Барич, у дома с синей крышей": "Барич, у дома с синей крышей",  # Russian (й)
    "Обреновац, возле школы": "Обреновац, возле школы",  # Russian (ы)
    "": "",
}
for src, want in cases.items():
    got = to_latin(src)
    assert got == want, (src, got, want)

assert is_serbian_cyrillic("Барич") and not is_serbian_cyrillic("Barič") and not is_serbian_cyrillic("Ясенак")
for lat in ("Barič", "Zabrežje", "Belo Polje", "Mislođin", "Jasenak", "Draževac", "Ostružnica", "Obrenovac"):
    assert to_latin(to_cyrillic(lat)) == lat, lat
assert to_cyrillic("Belo Polje") == "Бело Поље" and to_cyrillic("Jasenak") == "Јасенак"
print("TRANSLIT OK")
