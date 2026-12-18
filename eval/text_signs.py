"""Do signs from the posts' text (colour, breed, size) help to rank the real pairs? (Andrey, 16.12.2026)

Reads the local test base of the external sites (local/extdb: review.json -- 177 lost animals with their 20 nearest
found ones by photo -- eye_pairs.json -- the pairs found by eye -- and ext.db -- the posts' texts). For every
candidate: the signs on both sides, a contradiction (both known and disjoint) or an agreement. Prints how often the
real pairs contradict (harm), how often the other candidates of the nearest few do (benefit: they would not be
raised), and where the real pairs would stand if contradicting candidates went after the others.

    python eval/text_signs.py [local/extdb] [--show]
    python eval/text_signs.py --test     # the parser on texts of real posts
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import unicodedata
from collections import Counter

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from translit import is_serbian_cyrillic, to_latin  # noqa: E402

# Colour words -> classes. Brown, red, ginger, yellow, golden and tan are one class "warm": people call the same coat
# any of them. Patterns are matched on whole words of the text (Serbian in Latin without diacritics, Russian, English).
COLOURS = {
    "black": r"crn\w*|черн\w*|чёрн\w*|black",
    "white": r"bel[aieou]|beo|belo\w*|bela\w*|beli\w*|бел\w*|white",
    "warm": (r"braon\w*|smedj\w*|rid\w*|zut\w*|zlatn\w*|narandz\w*|oranz\w*|cokolad\w*|riđ\w*|коричн\w*|рыж\w*|"
             r"золот\w*|ж[её]лт\w*|оранж\w*|шоколад\w*|подпал\w*|бежев\w*|crven\w*|красн\w*|bez[aeiou]\w*|brown|red|ginger|"
             r"golden|orange|yellow|tan"),
    "grey": r"siv\w*|сер(?:ый|ая|ое|ые|о|ого|ой)\b|сер[оа]-\w*|gr[ae]y",
    "tabby": r"tigrast\w*|prugast\w*|полосат\w*|тигров\w*|tabby",
    "tricolour": r"trobojn\w*|kaliko|kornjac\w*|черепах\w*|тр[её]хцвет\w*|tricolou?r|calico|tortoise\w*",
    "cream": r"krem\w*|крем\w*|cream",
    "dark": r"tamn\w*|т[её]мн\w*|dark",
    "light": r"svetl\w*|светл\w*|light",
}
# a tabby, tricolour or "dark" coat may be named by the other colours
EXPAND = {"tabby": {"grey", "warm", "black"}, "tricolour": {"black", "white", "warm"}, "dark": {"black", "warm", "grey"},
          "cream": {"white", "warm"}, "light": {"white", "warm", "grey"}}
# "tamno sive", "тёмно-рыжий", "svetlo braon": a shade of the next colour, not a colour of its own
SHADE = r"(?:tamno|темно|тёмно|svetlo|светло)[\s-]*"
# Colour words that are not the coat (found by hand, 16.12.2026). Dropped: the collar or harness ("crveno crna
# ogrlica", "braon koznu ogrlicu") and places ("Belo polje", "Beli potok"). Marks, kept apart from the coat: "bela sa
# crnim šarama" (coat white, marks black), "тёмный с белым пятном на груди", "crni pas sa belim prsima", "malo belog".
# Andrey, 16.12.2026: a mostly black dog with some white must not be matched to white ones -- only the coats are
# compared. Words before the collar, place or mark go back to a comma or a full stop, at most 3, and not past "sa",
# "с", "with" (the coat is named before them: "bela | sa crnim šarama"); after a mark, up to 2 words ("šapa je bela",
# "лапы белые").
DROP_AFTER = (r"ogrlic\w*|ошейник\w*|povod\w*|поводк\w*|masn\w*|ам|am|leptir\w*|polj\w*|potok\w*|oprsk\w*|"
              r"snal\w*|kopc\w*|застеж\w*|застёж\w*|retriv\w*|ретрив\w*|sprej\w*|lanc\w*|lanac")
MARK_AFTER = (r"sar[aeiu]\w*|flek\w*|beleg\w*|pjeg\w*|peg[aeiou]\w*|mrlj\w*|oznak\w*|pramen\w*|пятн\w*|"
              r"проточин\w*|отметин\w*|подпалин\w*|крап\w*|участк\w*|delov\w*|stomak\w*|grud\w*|груд\w*|prs\w*|"
              r"живот\w*|брюх\w*|sap[aeiou]\w*|sapic\w*|lap\w*|лап\w*|nog\w*|ног\w*|чулк\w*|морд\w*|njusk\w*|"
              r"нос\w*|usi|uho\w*|ush\w*|уш\w*|ok[aou]m?|ocima|glav\w*|голов\w*|глаз\w*|oci|vrat\w*|ше[ияе]|"
              r"rep\w*|хвост\w*|vrh\w*|кончик\w*|воротник\w*|манишк\w*|spin\w*|спин\w*|led\w*")
# words that may stand between a colour and its mark: before it "bele i crne šare", after it only "šapa je bela"
# ("bela šara na grudima i braon žute boje je": the coat after "i" is not the chest's)
FILLER = {"i", "и", "je", "su", "-", "/", "malo", "nesto", "немного"}
FILLER_AFTER = {"je", "su", "-", "/"}
# "a little white", "some white": a mark wherever it stands
MARK_BEFORE = r"malo|malko|nesto|немного|чуть|slightly|some"
# "mostly white": that colour is the coat
MAIN_BEFORE = r"pretezno|uglavnom|skoro|gotovo|potpuno|skroz|cel[aio]|izrazito|преимущественно|почти|полностью|целиком|mostly|all"
# "nestala sa još dva crna psa": the colours after "još" are other animals
DROP_FWD = r"jos|још|еще|ещё"
STOP = {"sa", "s", "с", "со", "with", "a", "но", "ali", "bez", "без", "nema"}
COLOUR_WORD = None  # set below, from COLOURS


def _is_colour(w: str) -> bool:
    return bool(COLOUR_WORD.fullmatch(w))


def split_coat(t: str) -> tuple[str, str, str]:
    """(coat text, marks text, main text). Collars, clasps, places, "zlatni retriver": the words up to 2 before and
    after are dropped (up to a comma or "sa"). Marks: only colour words right before ("bele i crne šare") or after
    ("šapa je bela") go to the marks. main: the colour right after "mostly", "potpuno"..."""
    words = re.findall(r"\w+|[^\w\s]", t)
    drop, mark, main = set(), set(), set()
    for i, w in enumerate(words):
        if re.fullmatch(DROP_AFTER, w):
            for rng in (range(i - 1, max(i - 3, -1), -1), range(i + 1, min(i + 3, len(words)))):
                for j in rng:
                    if words[j] in STOP or not re.fullmatch(r"\w+", words[j]):
                        break
                    drop.add(j)
        elif re.fullmatch(MARK_AFTER, w):
            for rng, fill in ((range(i - 1, max(i - 5, -1), -1), FILLER), (range(i + 1, min(i + 4, len(words))), FILLER_AFTER)):
                for j in rng:
                    if _is_colour(words[j]):
                        mark.add(j)
                    elif words[j] not in fill:
                        break
        if re.fullmatch(DROP_FWD, w):
            for j in range(i + 1, min(i + 4, len(words))):
                if not re.fullmatch(r"\w+", words[j]):
                    break
                drop.add(j)
        if re.fullmatch(MARK_BEFORE, w) and i + 1 < len(words):
            mark.add(i + 1)
        if re.fullmatch(MAIN_BEFORE, w) and i + 1 < len(words):
            main.add(i + 1)
    pick = lambda keep: " ".join(w for i, w in enumerate(words) if keep(i))
    return (pick(lambda i: i not in drop and i not in mark), pick(lambda i: i in mark and i not in drop),
            pick(lambda i: i in main and i not in drop))


BREEDS = {
    # small white long-haired: people mix them up (a bichon posted as a maltese), one class
    "maltese": r"maltez\w*|мальти\w*|болонк\w*|maltese|bison\w*|bichon|бишон\w*|havansk\w*|хаванск\w*|koton\w*",
    "setter": r"seter\w*|сеттер\w*|setter",
    "sarplaninac": r"sarplan\w*|sarolan\w*|шарплан\w*",
    "cane_corso": r"(?:cane|kane)\s+kors\w*|(?:cane|kane)\s+cors\w*|корсо",
    "dachshund": r"jazavic\w*|такс[аы]?|dachshund",
    "puli": r"pulin\w*|puli|пули",
    "lagotto": r"lagot\w*",
    "jack_russell": r"dzek\w*|rasel\w*|джек\w*",
    "breton": r"breton\w*|бретон\w*",
    # shepherds: a malinois and a "vučjak" (German shepherd) look alike to many
    "shepherd": (r"nemack\w*\s+ovcar\w*|немецк\w*\s+овчарк\w*|vucjak\w*|german shepherd|malino\w*|малинуа|malinois|"
                 r"бельгийск\w*\s+овчарк\w*"),
    "husky": r"haski|хаски|husky",
    "labrador": r"labrador\w*|лабрадор\w*",
    "pit_bull": r"pit\s*bul\w*|питбул\w*",
    "retriever": r"retriv\w*|ретрив\w*|retriever",
}
# "a mix", "of the type of": the breed is a guess, it never contradicts
LOOSE = r"mesan\w*|мешан\w*|помес\w*|метис\w*|u tipu|похож\w*|типа|mix\w*|mesavin\w*|kao|как"
SIZES = {"small": r"mal[aiou]|malen\w*|маленьк\w*|небольш\w*|small", "large": r"velik\w*|krupn\w*|крупн\w*|больш\w*|large|big"}


def norm(text: str) -> str:
    """Lower case; Serbian Cyrillic -> Latin; Latin without diacritics (č -> c, đ -> dj)."""
    text = text or ""
    if is_serbian_cyrillic(text):
        text = to_latin(text)
    return _strip(text.lower().replace("đ", "dj"))


def _strip(text: str) -> str:
    """Only Latin letters lose their accents (й, ё stay)."""
    out = []
    for ch in unicodedata.normalize("NFD", text):
        if unicodedata.combining(ch) and out and out[-1].isascii():
            continue
        out.append(ch)
    return unicodedata.normalize("NFC", "".join(out))


def find(patterns: dict, text: str) -> set:
    return {k for k, p in patterns.items() if re.search(rf"(?<!\w)(?:{p})(?!\w)", text)}


def signs(texts: list[str], names: list[str] = ()) -> dict:
    """texts: facts and description; names: the posts' names, for the breed only ("maltezerka" is a breed, "Bela" is
    no colour)."""
    # a capitalised colour word inside a sentence is a name: "drugi staford Bela", "Bloki и Bela"
    texts = [re.sub(r"(?<=[a-zčćšžđа-яё] )[A-ZČĆŠŽĐА-ЯЁ]\w+",
                    lambda m: "_" if COLOUR_WORD.fullmatch(norm(m.group())) else m.group(), x or "") for x in texts]
    t = "\n".join(norm(x) for x in texts)
    tn = " ".join(norm(x) for x in (*texts, *names))
    # a structured "Окрас: ...;" (pomoc.vmtech.rs) is the coat; the story after it may speak of other dogs
    m = re.findall(r"окрас:\s*([^;\n]*)", t)
    src = " , ".join(m) if m else t
    src = re.sub(rf"(?<!\w){SHADE}(?=(?:{'|'.join(COLOURS.values())})(?!\w))", "", src)
    coat, marks, main = split_coat(src)
    colours = find(COLOURS, find_main(main, coat))
    named = set(colours)  # as written, for showing; "colour" has what they may also be called
    for k in list(colours):
        colours |= EXPAND.get(k, set())
    return {"colour": colours, "named": named, "marks": find(COLOURS, marks) - colours,
            "breed": find(BREEDS, tn), "loose": bool(re.search(rf"(?<!\w)(?:{LOOSE})(?!\w)", tn)),
            "size": find(SIZES, t)}


COLOUR_WORD = re.compile("|".join(f"(?:{p})" for p in COLOURS.values()))


def find_main(main: str, coat: str) -> str:
    """The coat text, or only the colour said to be the main one ("pretezno bela") when there is one."""
    return main if find(COLOURS, main) else coat


def compare(a: dict, b: dict) -> dict:
    """Per sign: "agree", "contra" or None (unknown on a side)."""
    out = {}
    out["colour"] = None if not (a["colour"] and b["colour"]) else "agree" if a["colour"] & b["colour"] else "contra"
    if a["breed"] and b["breed"]:
        out["breed"] = "agree" if a["breed"] & b["breed"] else None if a["loose"] or b["loose"] else "contra"
    else:
        out["breed"] = None
    sa, sb = a["size"], b["size"]  # only counted: "malo veca", "krupne oci" -- too loose to act on
    out["size"] = None if len(sa) != 1 or len(sb) != 1 else "agree" if sa == sb else "contra"
    return out


def contra(cmp: dict) -> bool:
    return cmp["colour"] == "contra" or cmp["breed"] == "contra"


# Texts of real posts from the base (16.12.2026) and what they mean: (text, coat, marks). Run with --test.
CASES = [
    ("Crni pas pulin sa belim prsima", {"black"}, {"white"}),
    ("Crni pas, sa malo belog ispod vrata", {"black"}, {"white"}),
    ("Crn mužjak bez repa, nižeg rasta", {"black"}, set()),
    ("Macka pretezno bela sa zutim i crnim sarama po glavi", {"white"}, {"black", "warm"}),
    ("Mešanac, bela sa crnim šarama", {"white"}, {"black"}),
    ("Narandzasta, crna njuska i usi", {"warm"}, {"black"}),
    ("ima belu saru na grudima i braon zute boje je", {"warm"}, {"white"}),
    ("Trazimo Štene Cane Corso. Crne boje,sa belom pegom na grudima.", {"black"}, {"white"}),
    ("Rea: Crveno crna ogrlica , Jack Russel", set(), set()),
    ("Ogrlica je crvena, platnena, plasticna crna snala", set(), set()),
    ("Izgubljen pas. Viđen pas ispod mosta u Belom polju.", set(), set()),
    ("Beo, mužijak, krupniji zlatni retriver", {"white"}, set()),
    ("Tamno sive boje, preplasena", {"grey"}, set()),
    ("Dva psa su nestala jedan mesanac-Bleki drugi staford Bela.", set(), set()),
    ("Nestala sa jos dva crna psa- javiti se", set(), set()),
    ("Вид животного: Собака; Окрас: Чёрный\nНе объединено с рыжей Kira", {"black"}, set()),
    ("Окрас: Тёмный с белым пятном на груди", {"dark", "black", "warm", "grey"}, {"white"}),
    ("Окрас: Рыжий с тёмной спиной", {"warm"}, {"dark"}),
]


def selftest() -> bool:
    bad = 0
    for text, coat, marks in CASES:
        g = signs([text])
        if g["colour"] != coat or g["marks"] != marks:
            bad += 1
            print(f"FAIL {text!r}: coat {sorted(g['colour'])} marks {sorted(g['marks'])}, "
                  f"expected {sorted(coat)} {sorted(marks)}")
    # a black dog with some white is never matched to a white one (Andrey, 16.12.2026)
    if compare(signs(["Crni pas sa belim prsima"]), signs(["Beli pas"]))["colour"] != "contra":
        bad += 1
        print("FAIL black with a white chest vs white: not a contradiction")
    print(f"{len(CASES) + 1 - bad} of {len(CASES) + 1} cases passed")
    return not bad


def main():
    if "--test" in sys.argv:
        sys.exit(0 if selftest() else 1)
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    root = args[0] if args else "local/extdb"
    show = "--show" in sys.argv
    review = json.load(open(os.path.join(root, "review.json")))
    eye = json.load(open(os.path.join(root, "eye_pairs.json")))
    db = sqlite3.connect(os.path.join(root, "ext.db"))
    db.row_factory = sqlite3.Row
    # facts and description only: the name ("Bela", "Crna") is no colour
    text = {f"{r['source']}:{r['ext_id']}": "\n".join(x for x in (r["facts"], r["description"]) if x)
            for r in db.execute("SELECT * FROM items")}
    names_of = {f"{r['source']}:{r['ext_id']}": r["name"] or "" for r in db.execute("SELECT * FROM items")}

    def group_signs(posts):
        return signs([text.get(p["key"], "") for p in posts], [names_of.get(p["key"], "") for p in posts])

    real = {(e["lost"], e["found"]) for e in eye}
    stats = {"real": Counter(), "other_top": Counter(), "other_all": Counter(), "breed_top": Counter()}
    ranks = []
    for q in review:
        qs = group_signs(q["posts"])
        qkeys = {p["key"] for p in q["posts"]}
        rows = []
        for rank, c in enumerate(q["cands"], 1):
            ckeys = {p["key"] for p in c["posts"]}
            is_real = any((l, f) in real for l in qkeys for f in ckeys)
            cmp = compare(qs, group_signs(c["posts"]))
            is_contra = contra(cmp)
            rows.append((rank, c["score"], is_real, cmp, is_contra))
            for name in ("real",) if is_real else ("other_all",) + (("other_top",) if rank <= 3 else ()):
                st = stats[name]
                st["n"] += 1
                for sign, v in cmp.items():
                    st[f"{sign} {v or 'unknown'}"] += 1
                st["any contra"] += is_contra
            if is_real and show:
                print(f"#{q['id']} rank {rank} {cmp}\n   L: {[text.get(k, '')[:120] for k in qkeys]}\n"
                      f"   F: {[text.get(k, '')[:120] for k in ckeys]}")
        # contradicting candidates go after the others, the order by score kept otherwise
        # A: contradicting candidates go after the others, the order by score kept otherwise;
        # B: as A, and the same breed (both named) goes first
        a = sorted(rows, key=lambda r: (r[4], -r[1]))
        b = sorted(rows, key=lambda r: (r[4], r[3]["breed"] != "agree", -r[1]))
        pos = lambda order, r: next(i for i, x in enumerate(order, 1) if x is r)
        ranks += [(r[0], pos(a, r), pos(b, r)) for r in rows if r[2]]
        top3 = rows[:3]
        stats["breed_top"]["n"] += 1
        stats["breed_top"]["agree in top 3"] += sum(r[3]["breed"] == "agree" for r in top3)
        stats["breed_top"]["agree in top 3, real"] += sum(r[3]["breed"] == "agree" and r[2] for r in top3)

    for name, st in stats.items():
        n = st["n"]
        if name == "breed_top":
            print(f"same breed among the nearest 3: {st['agree in top 3']}, of them real pairs: "
                  f"{st['agree in top 3, real']}")
            continue
        print(f"{name}: {n} candidates")
        for sign in ("colour", "breed", "size"):
            print(f"   {sign}: " + ", ".join(f"{v} {st[f'{sign} {v}']} ({100 * st[f'{sign} {v}'] / max(n, 1):.0f}%)"
                                            for v in ("agree", "contra", "unknown")))
        print(f"   colour or breed contradicts: {st['any contra']} ({100 * st['any contra'] / max(n, 1):.0f}%)")
    top = lambda k: sum(1 for r in ranks if r[k] <= 3)
    moved = lambda k: ", ".join(f"{r[0]}->{r[k]}" for r in ranks if r[0] != r[k]) or "none"
    print(f"real pairs: {len(ranks)}; in the nearest 3 by photo: {top(0)}; A (contradictions down): {top(1)}, "
          f"moved {moved(1)}; B (and the same breed up): {top(2)}, moved {moved(2)}")


if __name__ == "__main__":
    main()
