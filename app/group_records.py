"""The volunteer group's own records here (Andrey, 14.12.2026: the group's main database moves to this server).

On top of the animals the group uploads through /api/v1 (group_api.py): the status of an animal, the people looking
for a lost animal ("seekers": an owner's name, phone, Telegram, a note, a status), which lost animals each seeker looks
for (many to many, possibly none), which found animals were shown to which seeker and what came of it, and the history
of every change: what, when, by whom. "Who" is the volunteer's name as typed in /grupa (not checked) or API for the
group's bot. Used by the API (group_api.py) and the group's web pages (group_web.py).

Every function takes the group and refuses (RecordError 404 "not_found") a record of another group, as if it did not
exist. Animals are named by the group's id (ext_id), seekers and showings by our row id.

Expiry: a seeker with no animal linked and no change for GROUP_DAYS is deleted (cleanup(), with the site's hourly
cleanup); its showings and history go with it. Deleting an animal (DELETE, a new PUT never does, expiry) removes its
links to seekers, its showings as the found animal and its history (foreign keys, ON DELETE CASCADE); a showing made
"from the card" of a lost animal keeps going without that reference. Docs: docs/features/group-api.md.
"""
from __future__ import annotations

import re
import time
import unicodedata

import config
import db
import translit

API = "API"  # "who" of the changes the group's bot makes through /api/v1
STATUSES = {"lost": ("searching", "found", "dead", "closed"),
            "found": ("street", "foster", "shelter", "returned", "dead")}  # the first one is the default
SEEKER_STATUSES = ("searching", "found", "stopped")
RESULTS = ("no", "maybe", "yes")
# Seeker fields: max length. Too long: RecordError 400 "<field>_too_long".
SEEKER_TEXTS = {"name": 80, "phone": 30, "telegram": 64, "note": 1000}
NOTE_MAX = 1000       # a showing's note
WHO_MAX = 40
HISTORY_TEXT = 200    # old / new values in the history are cut to this
MIN_PHONE_DIGITS = 6  # shorter: never used to find the same seeker again
SEARCH_LIMIT = 50


class RecordError(Exception):
    """status 404 "not_found" (missing or another group's), 400 with a code for bad input."""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


# ---------------------------------------------------------------- small helpers

def _clean(value, most: int, code: str, *, lines: bool = False) -> str:
    """A text field: str or None, control characters out (newlines kept if lines), stripped, at most `most`."""
    if value is not None and not isinstance(value, str):
        raise RecordError(400, f"bad_{code}")
    v = "".join(ch for ch in (value or "") if (lines and ch == "\n") or ord(ch) >= 32).strip()
    if not lines:
        v = " ".join(v.split())
    if len(v) > most:
        raise RecordError(400, f"{code}_too_long")
    return v


def who_of(name) -> str:
    """The volunteer's name for the history, as typed: one line, at most WHO_MAX. Empty: RecordError 400 "no_who"."""
    v = _clean(name if isinstance(name, str) else "", 10_000, "who")[:WHO_MAX].strip()
    if not v:
        raise RecordError(400, "no_who")
    return v


def phone_digits(phone: str | None) -> str:
    """Digits of a phone number in one form for search and de-duplication: "+381 (0)64 123-4567", "00381641234567"
    and "064/123 4567" all give "0641234567". Other countries' numbers: their digits."""
    d = re.sub(r"\D", "", phone or "")
    if d.startswith("00"):
        d = d[2:]
    if d.startswith("381"):
        rest = d[3:]
        d = "0" + (rest[1:] if rest.startswith("0") else rest)
    return d


def fold(text: str | None) -> str:
    """For name search: Latin, no diacritics, case-folded ("Đorđević", "Ђорђевић" -> "djordjevic" / "dordevic")."""
    t = translit.to_latin(text or "").replace("đ", "dj").replace("Đ", "Dj")
    t = unicodedata.normalize("NFKD", t)
    return "".join(ch for ch in t if not unicodedata.combining(ch)).casefold()


def _short(v) -> str | None:
    if v is None or v == "":
        return None
    v = str(v)
    return v if len(v) <= HISTORY_TEXT else v[:HISTORY_TEXT - 1] + "…"


def _event(c, grp, who, what, old=None, new=None, *, animal=None, seeker=None, showing=None, at=None):
    c.execute("INSERT INTO group_history (grp, animal_id, seeker_id, showing_id, what, old, new, who, at) "
              "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
              (grp, animal, seeker, showing, what, _short(old), _short(new), who, at or time.time()))


def animal_status(a) -> str:
    """The status of a group_animals row (NULL before 15.12.2026: the kind's default)."""
    s = a["status"] if "status" in a.keys() else None
    return s if s in STATUSES.get(a["kind"], ()) else STATUSES[a["kind"]][0]


def check_status(kind: str, status) -> str:
    s = status.strip().lower() if isinstance(status, str) else status
    if s not in STATUSES[kind]:
        raise RecordError(400, "bad_status")
    return s


# ---------------------------------------------------------------- rows of the group

def _animal(c, grp, ext_id, kind=None):
    a = c.execute("SELECT * FROM group_animals WHERE grp=? AND ext_id=?", (grp, ext_id)).fetchone()
    if a is None:
        raise RecordError(404, "not_found")
    if kind and a["kind"] != kind:
        raise RecordError(400, f"need_{kind}")  # e.g. a showing of a lost animal: need_found
    return a


def _seeker(c, grp, seeker_id):
    try:
        sid = int(seeker_id)
    except (TypeError, ValueError):
        raise RecordError(404, "not_found")
    s = c.execute("SELECT * FROM group_seekers WHERE grp=? AND id=?", (grp, sid)).fetchone()
    if s is None:
        raise RecordError(404, "not_found")
    return s


def _showing(c, grp, showing_id):
    try:
        wid = int(showing_id)
    except (TypeError, ValueError):
        raise RecordError(404, "not_found")
    w = c.execute("SELECT * FROM group_showings WHERE grp=? AND id=?", (grp, wid)).fetchone()
    if w is None:
        raise RecordError(404, "not_found")
    return w


def _seeker_dict(s) -> dict:
    return {k: s[k] for k in ("id", "name", "phone", "telegram", "note", "status", "created_by", "created_at",
                              "updated_at")}


def _showings(c, where: str, args) -> list[dict]:
    rows = c.execute(
        "SELECT w.*, s.name s_name, s.phone s_phone, f.ext_id f_ext, f.species f_species, l.ext_id l_ext "  # nosec B608: where from the code
        "FROM group_showings w JOIN group_seekers s ON s.id=w.seeker_id JOIN group_animals f ON f.id=w.animal_id "
        f"LEFT JOIN group_animals l ON l.id=w.lost_id WHERE {where} ORDER BY w.updated_at DESC, w.id DESC", args)
    return [{"id": r["id"], "seeker": r["seeker_id"], "seeker_name": r["s_name"], "seeker_phone": r["s_phone"],
             "animal": r["f_ext"], "species": r["f_species"], "lost": r["l_ext"], "result": r["result"],
             "note": r["note"], "who": r["who"], "created_at": r["created_at"], "updated_at": r["updated_at"]}
            for r in rows]


# ---------------------------------------------------------------- animals

def set_animal_status(grp: str, ext_id: str, status: str, who: str) -> str:
    """Changes the status of the group's animal (STATUSES of its kind); an unchanged status is not recorded. Returns
    the status. Counts as a change of the animal: its updated_at (GROUP_DAYS) starts again."""
    who = who_of(who) if who != API else API
    with db.tx() as c:
        a = _animal(c, grp, ext_id)
        return set_status_in(c, grp, a, check_status(a["kind"], status), who)


PLACE_MAX, KEEPER_MAX = 200, 100


def set_animal_info(grp: str, ext_id: str, who: str, *, status=None, place=None, keeper=None) -> None:
    """The animal's card form: its status and, for a found animal, where it is now (place) and the contact of the
    volunteer who knows (keeper); both optional (Andrey, 15.12.2026). None: unchanged, "": cleared. Everything is
    checked before anything is saved; changes go into the history and count as a change of the animal."""
    who = who_of(who) if who != API else API
    with db.tx() as c:
        a = _animal(c, grp, ext_id)
        st = check_status(a["kind"], status) if status is not None else None
        new = {}
        for col, value, most in (("place", place, PLACE_MAX), ("keeper", keeper, KEEPER_MAX)):
            if value is None:
                continue
            v = _clean(value, most, col) or None
            if v and a["kind"] != "found":
                raise RecordError(400, "need_found")
            if (a[col] or None) != v:
                new[col] = v
        if st is not None:
            set_status_in(c, grp, a, st, who)
        if new:
            c.execute(f"UPDATE group_animals SET {', '.join(f'{k}=?' for k in new)}, updated_at=? "  # nosec B608
                      "WHERE id=?", (*new.values(), time.time(), a["id"]))  # column names from the code above
            for k, v in new.items():
                _event(c, grp, who, k, a[k], v, animal=a["id"])


def set_status_in(c, grp, a, status, who) -> str:
    """set_animal_status inside a transaction (c), for a group_animals row already read; status checked already."""
    old = a["status"] or animal_status(a)  # after a change of kind: the old kind's status, for the history
    if status != old or a["status"] is None:
        c.execute("UPDATE group_animals SET status=?, updated_at=? WHERE id=?", (status, time.time(), a["id"]))
        if status != old:
            _event(c, grp, who, "status", old, status, animal=a["id"])
    return status


def animal_records(grp: str, ext_id: str) -> dict:
    """Status, seekers and showings of the group's animal: for a lost one, what its seekers were shown; for a found
    one, to whom it was shown."""
    with db.tx() as c:
        return records_of(c, grp, _animal(c, grp, ext_id))


def records_of(c, grp, a) -> dict:
    """animal_records for a group_animals row already read (with connection c)."""
    seekers = [_seeker_dict(s) for s in c.execute(
        "SELECT s.* FROM group_seekers s JOIN group_seeker_animals l ON l.seeker_id=s.id "
        "WHERE l.animal_id=? AND s.grp=? ORDER BY l.created_at, s.id", (a["id"], grp))]
    if a["kind"] == "found":
        showings = _showings(c, "w.grp=? AND w.animal_id=?", (grp, a["id"]))
    else:
        showings = _showings(c, "w.grp=? AND (w.lost_id=? OR w.seeker_id IN (SELECT seeker_id FROM "
                                "group_seeker_animals WHERE animal_id=?))", (grp, a["id"], a["id"]))
    return {"status": animal_status(a), "seekers": seekers, "showings": showings}


# ---------------------------------------------------------------- seekers

def _seeker_fields(fields: dict, prefix: str = "") -> dict:
    """The seeker fields present in `fields` (name, phone, telegram, note, status), cleaned; absent ones left out.
    Error codes get the prefix ("owner_" in the API: owner_name_too_long)."""
    out = {}
    try:
        for name, most in SEEKER_TEXTS.items():
            if name in fields:
                v = _clean(fields[name], most, name, lines=name == "note")
                if name == "telegram":
                    v = v.replace(" ", "")
                out[name] = v or None
        if "status" in fields:
            s = fields["status"].strip().lower() if isinstance(fields["status"], str) else None
            if s not in SEEKER_STATUSES:
                raise RecordError(400, "bad_status")
            out["status"] = s
    except RecordError as e:
        if not prefix or e.code == "bad_status":
            raise
        code = "bad_" + prefix + e.code[4:] if e.code.startswith("bad_") else prefix + e.code
        raise RecordError(e.status, code)
    return out


def create_seeker(grp: str, who: str, *, animal: str | None = None, **fields) -> int:
    """A new seeker of the group: name, phone, telegram, note (at least one of name / phone / telegram), status
    (default searching); linked at once to the group's lost animal `animal` (its id) if given. Returns the seeker's
    id. Does not look for the same phone: find_seekers first if needed."""
    who = who_of(who)
    unknown = set(fields) - set(SEEKER_TEXTS) - {"status"}
    if unknown:
        raise TypeError(f"unknown seeker fields {sorted(unknown)}")
    with db.tx() as c:
        a = _animal(c, grp, animal, "lost") if animal is not None else None
        sid = _create(c, grp, who, _seeker_fields(fields))
        if a is not None:
            _link(c, grp, sid, a, who)
        return sid


def _create(c, grp, who, f: dict) -> int:
    if not (f.get("name") or f.get("phone") or f.get("telegram")):
        raise RecordError(400, "empty_seeker")
    t = time.time()
    sid = c.execute(
        "INSERT INTO group_seekers (grp, name, phone, phone_digits, telegram, note, status, created_by, created_at, "
        "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (grp, f.get("name"), f.get("phone"), phone_digits(f.get("phone")) or None, f.get("telegram"), f.get("note"),
         f.get("status") or SEEKER_STATUSES[0], who, t, t)).lastrowid
    _event(c, grp, who, "created", None, f.get("name") or f.get("phone") or f.get("telegram"), seeker=sid, at=t)
    return sid


def update_seeker(grp: str, seeker_id, who: str, **fields) -> dict:
    """Changes the given fields of the group's seeker (name, phone, telegram, note, status; "" or None clears a text
    field), one history line per field that really changed. Returns the seeker (a dict)."""
    who = who_of(who)
    unknown = set(fields) - set(SEEKER_TEXTS) - {"status"}
    if unknown:
        raise TypeError(f"unknown seeker fields {sorted(unknown)}")
    with db.tx() as c:
        s = _seeker(c, grp, seeker_id)
        _update(c, grp, s, _seeker_fields(fields), who)
        return _seeker_dict(_seeker(c, grp, s["id"]))


def _update(c, grp, s, f: dict, who) -> bool:
    changed = {k: v for k, v in f.items() if (s[k] or None) != v}
    after = {k: changed.get(k, s[k]) for k in ("name", "phone", "telegram")}
    if not any(after.values()):
        raise RecordError(400, "empty_seeker")
    if not changed:
        return False
    t = time.time()
    if "phone" in changed:
        changed["phone_digits"] = phone_digits(changed["phone"]) or None
    # SQL below: column names are SEEKER_TEXTS / status / phone_digits, checked in _seeker_fields
    c.execute(f"UPDATE group_seekers SET {', '.join(f'{k}=?' for k in changed)}, updated_at=? WHERE id=?",  # nosec B608
              (*changed.values(), t, s["id"]))
    for k, v in changed.items():
        if k != "phone_digits":
            _event(c, grp, who, k, s[k], v, seeker=s["id"], at=t)
    return True


def _touch(c, seeker_id, t=None):
    c.execute("UPDATE group_seekers SET updated_at=? WHERE id=?", (t or time.time(), seeker_id))


def link_animal(grp: str, seeker_id, ext_id: str, who: str) -> bool:
    """The seeker looks for the group's lost animal ext_id. False: they were linked already."""
    who = who_of(who)
    with db.tx() as c:
        return _link(c, grp, _seeker(c, grp, seeker_id)["id"], _animal(c, grp, ext_id, "lost"), who)


def _link(c, grp, sid, a, who) -> bool:
    t = time.time()
    if c.execute("INSERT OR IGNORE INTO group_seeker_animals (seeker_id, animal_id, created_at) VALUES (?, ?, ?)",
                 (sid, a["id"], t)).rowcount == 0:
        return False
    _touch(c, sid, t)
    _event(c, grp, who, "link", None, a["ext_id"], seeker=sid, animal=a["id"], at=t)
    return True


def unlink_animal(grp: str, seeker_id, ext_id: str, who: str) -> bool:
    """The seeker no longer looks for the animal. False: they were not linked. The seeker stays (cleanup() deletes a
    seeker with no animals after GROUP_DAYS without changes)."""
    who = who_of(who)
    with db.tx() as c:
        sid = _seeker(c, grp, seeker_id)["id"]
        a = _animal(c, grp, ext_id)
        if c.execute("DELETE FROM group_seeker_animals WHERE seeker_id=? AND animal_id=?", (sid, a["id"])).rowcount == 0:
            return False
        t = time.time()
        _touch(c, sid, t)
        _event(c, grp, who, "unlink", a["ext_id"], None, seeker=sid, at=t)  # on the seeker only: the link is gone
        return True


def get_seeker(grp: str, seeker_id) -> dict:
    """The group's seeker (a dict) with "animals": the lost animals they look for ({id, kind, species, status, area}),
    and "showings": the found animals they were shown."""
    with db.tx() as c:
        s = _seeker(c, grp, seeker_id)
        out = _seeker_dict(s)
        out["animals"] = [{"id": a["ext_id"], "kind": a["kind"], "species": a["species"], "status": animal_status(a),
                           "area": a["area"] or ""} for a in c.execute(
            "SELECT a.* FROM group_animals a JOIN group_seeker_animals l ON l.animal_id=a.id "
            "WHERE l.seeker_id=? AND a.grp=? ORDER BY l.created_at, a.id", (s["id"], grp))]
        out["showings"] = _showings(c, "w.grp=? AND w.seeker_id=?", (grp, s["id"]))
        return out


def list_seekers(grp: str, status: str | None = None, offset: int = 0, limit: int = 60) -> tuple[list[dict], int]:
    """The group's seekers, recently changed first, optionally of one status: (one page, how many in all). Each with
    "animals": the ids of their lost animals."""
    where, args = "grp=?", [grp]
    if status:
        if status not in SEEKER_STATUSES:
            raise RecordError(400, "bad_status")
        where += " AND status=?"
        args.append(status)
    with db.tx() as c:
        total = c.execute(f"SELECT COUNT(*) FROM group_seekers WHERE {where}", args).fetchone()[0]  # nosec B608
        rows = c.execute(f"SELECT * FROM group_seekers WHERE {where} ORDER BY updated_at DESC, id DESC "  # nosec B608
                         "LIMIT ? OFFSET ?", (*args, max(1, limit), max(0, offset))).fetchall()
        return [_with_animals(c, s) for s in rows], total


def _with_animals(c, s) -> dict:
    d = _seeker_dict(s)
    d["animals"] = [r["ext_id"] for r in c.execute(
        "SELECT a.ext_id FROM group_animals a JOIN group_seeker_animals l ON l.animal_id=a.id WHERE l.seeker_id=? "
        "ORDER BY l.created_at, a.id", (s["id"],))]
    return d


def same_phone(grp: str, phone, exclude=None) -> list[dict]:
    """The group's seekers with exactly these phone digits (phone_digits, at least MIN_PHONE_DIGITS), each with
    "animals" (ids): to warn before a second record of one person is made by hand."""
    d = phone_digits(phone)
    if len(d) < MIN_PHONE_DIGITS:
        return []
    with db.tx() as c:
        return [_with_animals(c, s) for s in c.execute(
            "SELECT * FROM group_seekers WHERE grp=? AND phone_digits=? AND id IS NOT ? ORDER BY id",
            (grp, d, exclude))]


def find_seekers(grp: str, q: str, limit: int = SEARCH_LIMIT) -> list[dict]:
    """The group's seekers whose name or Telegram contains q (any case, Latin or Cyrillic, with or without č ć š ž
    đ), or whose phone contains q's digits (at least 3; "+381 64", "064" and "64" all find 064...). Recently changed
    first; each with "animals" (ids)."""
    q = (q or "").strip()
    digits = re.sub(r"\D", "", q)
    by_phone = len(digits) >= 3 and len(digits) >= len(re.sub(r"[\s+()./-]", "", q)) - 1
    want = fold(q)
    if not want:
        return []
    nd = phone_digits(q)
    nd = (nd[1:] if nd.startswith("0") else nd) or digits   # "064 12" -> "6412": matches inside "06412..."
    out = []
    with db.tx() as c:
        for s in c.execute("SELECT * FROM group_seekers WHERE grp=? ORDER BY updated_at DESC, id DESC", (grp,)):
            if by_phone:
                hit = bool(s["phone_digits"]) and (nd in s["phone_digits"] or digits in s["phone_digits"])
            else:
                hit = want in fold(s["name"]) or want in fold(s["telegram"])
            if hit:
                out.append(_with_animals(c, s))
                if len(out) >= limit:
                    break
    return out


# ---------------------------------------------------------------- showings

def add_showing(grp: str, seeker_id, found: str, result: str, who: str, note: str = "",
                lost: str | None = None) -> int:
    """The group's found animal `found` was shown to the seeker; result no | maybe | yes, a note, optionally from the
    card of the lost animal `lost`. One showing per seeker and found animal: shown again, the same showing is
    updated (update_showing). Returns the showing's id."""
    who = who_of(who)
    result = _result(result)
    note = _clean(note, NOTE_MAX, "note", lines=True) or None
    with db.tx() as c:
        s = _seeker(c, grp, seeker_id)
        f = _animal(c, grp, found, "found")
        l = _animal(c, grp, lost, "lost") if lost else None
        w = c.execute("SELECT * FROM group_showings WHERE seeker_id=? AND animal_id=?", (s["id"], f["id"])).fetchone()
        if w is not None:
            _update_showing(c, grp, w, who, result, note or w["note"], l["id"] if l else w["lost_id"])
            return w["id"]
        t = time.time()
        wid = c.execute(
            "INSERT INTO group_showings (grp, seeker_id, animal_id, lost_id, result, note, who, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (grp, s["id"], f["id"], l["id"] if l else None, result, note, who,
                                                    t, t)).lastrowid
        _touch(c, s["id"], t)
        _event(c, grp, who, "showing", None, result, seeker=s["id"], animal=f["id"], showing=wid, at=t)
        if note:
            _event(c, grp, who, "note", None, note, seeker=s["id"], animal=f["id"], showing=wid, at=t)
        return wid


def update_showing(grp: str, showing_id, who: str, result: str | None = None, note: str | None = None) -> dict:
    """Changes the result and / or the note (None: unchanged, "" clears the note) of the group's showing; returns
    it (a dict as in get_seeker's "showings")."""
    who = who_of(who)
    result = _result(result) if result is not None else None
    note = (_clean(note, NOTE_MAX, "note", lines=True) or None) if note is not None else ...
    with db.tx() as c:
        w = _showing(c, grp, showing_id)
        _update_showing(c, grp, w, who, result or w["result"], w["note"] if note is ... else note, w["lost_id"])
        return _showings(c, "w.id=?", (w["id"],))[0]


def get_showing(grp: str, showing_id) -> dict:
    """The group's showing (a dict as in get_seeker's "showings")."""
    with db.tx() as c:
        return _showings(c, "w.id=?", (_showing(c, grp, showing_id)["id"],))[0]


def _return_plan(c, grp, w) -> list[tuple]:
    """What "it is the one, returned" changes for showing row w: [(record, row, new status)], record animal or seeker.
    The lost animal is the one the showing was made from, else the seeker's only lost animal (none if they look for
    several). Statuses already set are left out."""
    s = _seeker(c, grp, w["seeker_id"])
    f = c.execute("SELECT * FROM group_animals WHERE id=?", (w["animal_id"],)).fetchone()
    lost = None
    if w["lost_id"]:
        lost = c.execute("SELECT * FROM group_animals WHERE id=? AND kind='lost'", (w["lost_id"],)).fetchone()
    if lost is None:
        mine = c.execute("SELECT a.* FROM group_animals a JOIN group_seeker_animals l ON l.animal_id=a.id "
                         "WHERE l.seeker_id=? AND a.kind='lost'", (s["id"],)).fetchall()
        lost = mine[0] if len(mine) == 1 else None
    plan = []
    if lost is not None and animal_status(lost) != "found":
        plan.append(("animal", lost, "found"))
    if f is not None and f["kind"] == "found" and animal_status(f) != "returned":
        plan.append(("animal", f, "returned"))
    if s["status"] != "found":
        plan.append(("seeker", s, "found"))
    return plan


def return_plan(grp: str, showing_id) -> list[dict]:
    """What confirm_return would change for the group's showing: [{"record": "animal" | "seeker", "id": the group's
    animal id or our seeker id, "status": new}]; [] if nothing is left to change. Does not look at the result."""
    with db.tx() as c:
        return [{"record": rec, "id": row["ext_id"] if rec == "animal" else row["id"], "status": st}
                for rec, row, st in _return_plan(c, grp, _showing(c, grp, showing_id))]


def confirm_return(grp: str, showing_id, who: str) -> int:
    """A showing with the result "yes": the animal is back home. In one go: the lost animal (return_plan) -> found,
    the found animal -> returned, the seeker -> found. Refuses (400 "not_yes") a showing with another result.
    Returns how many statuses changed."""
    who = who_of(who)
    with db.tx() as c:
        w = _showing(c, grp, showing_id)
        if w["result"] != "yes":
            raise RecordError(400, "not_yes")
        plan = _return_plan(c, grp, w)
        for rec, row, st in plan:
            if rec == "animal":
                set_status_in(c, grp, row, st, who)
            else:
                _update(c, grp, row, {"status": st}, who)
        return len(plan)


def _result(result) -> str:
    r = result.strip().lower() if isinstance(result, str) else None
    if r not in RESULTS:
        raise RecordError(400, "bad_result")
    return r


def _update_showing(c, grp, w, who, result, note, lost_id):
    t = time.time()
    ids = {"seeker": w["seeker_id"], "animal": w["animal_id"], "showing": w["id"]}
    changed = False
    if result != w["result"]:
        _event(c, grp, who, "result", w["result"], result, at=t, **ids)
        changed = True
    if note != w["note"]:
        _event(c, grp, who, "note", w["note"], note, at=t, **ids)
        changed = True
    if changed or lost_id != w["lost_id"]:
        c.execute("UPDATE group_showings SET result=?, note=?, lost_id=?, who=?, updated_at=? WHERE id=?",
                  (result, note, lost_id, who, t, w["id"]))
        _touch(c, w["seeker_id"], t)


# ---------------------------------------------------------------- history

def history(grp: str, *, animal: str | None = None, seeker=None, showing=None, limit: int = 200) -> list[dict]:
    """What changed, newest first, for one of the group's records (give one of: animal = the group's id, seeker or
    showing = our id): [{what, old, new, who, at, animal (group's id or None), seeker, showing}]. An animal's history
    has its own changes, its links to seekers and, for a found one, its showings; a seeker's has theirs, links and
    showings."""
    with db.tx() as c:
        if animal is not None:
            col, rid = "animal_id", _animal(c, grp, animal)["id"]
        elif seeker is not None:
            col, rid = "seeker_id", _seeker(c, grp, seeker)["id"]
        elif showing is not None:
            col, rid = "showing_id", _showing(c, grp, showing)["id"]
        else:
            raise TypeError("history() needs animal, seeker or showing")
        rows = c.execute(f"SELECT h.*, a.ext_id FROM group_history h LEFT JOIN group_animals a ON a.id=h.animal_id "  # nosec B608
                         f"WHERE h.grp=? AND h.{col}=? ORDER BY h.at DESC, h.id DESC LIMIT ?", (grp, rid, limit))
        return [{"what": r["what"], "old": r["old"], "new": r["new"], "who": r["who"], "at": r["at"],
                 "animal": r["ext_id"], "seeker": r["seeker_id"], "showing": r["showing_id"]} for r in rows]


def animal_event(c, grp, a_id, what, old=None, new=None, who=API):
    """A line in an animal's history from group_api.put_animal (inside its transaction)."""
    _event(c, grp, who, what, old, new, animal=a_id)


# ---------------------------------------------------------------- the API's owner fields

def owner_fields(fields: dict) -> dict:
    """owner_name / owner_phone / owner_telegram of a PUT, cleaned: {name, phone, telegram} with the non-empty ones
    only (empty or null = not sent: the bot never clears what volunteers keep). Codes owner_name_too_long..."""
    raw = {k[6:]: fields[k] for k in ("owner_name", "owner_phone", "owner_telegram") if k in fields}
    return {k: v for k, v in _seeker_fields(raw, "owner_").items() if v}


def api_owner(c, grp: str, a, f: dict) -> int | None:
    """The owner sent with a lost animal (owner_fields), inside put_animal's transaction: the group's seeker with the
    same phone digits, else the seeker the API made for this animal earlier, else a new one; linked to the animal.
    An existing seeker gets the sent name / Telegram only where theirs is empty (volunteers' edits win), and a new
    phone only when found as the animal's API seeker (the owner's number changed). Returns the seeker's id."""
    if not f:
        return None
    s = None
    d = phone_digits(f.get("phone"))
    if len(d) >= MIN_PHONE_DIGITS:
        s = c.execute("SELECT * FROM group_seekers WHERE grp=? AND phone_digits=? ORDER BY id LIMIT 1",
                      (grp, d)).fetchone()
    by_phone = s is not None
    if s is None:
        s = c.execute("SELECT s.* FROM group_seekers s JOIN group_seeker_animals l ON l.seeker_id=s.id "
                      "WHERE s.grp=? AND l.animal_id=? AND s.created_by=? ORDER BY s.id LIMIT 1",
                      (grp, a["id"], API)).fetchone()
    if s is None:
        sid = _create(c, grp, API, f)
    else:
        sid = s["id"]
        change = {k: v for k, v in f.items() if k != "phone" and not s[k]}
        if "phone" in f and not by_phone:
            change["phone"] = f["phone"]
        _update(c, grp, s, change, API)
    _link(c, grp, sid, a, API)
    return sid


# ---------------------------------------------------------------- expiry

def cleanup():
    """Seekers with no animal linked and no change for GROUP_DAYS, with their showings and history."""
    with db.tx() as c:
        n = c.execute("DELETE FROM group_seekers WHERE updated_at < ? AND id NOT IN "
                      "(SELECT seeker_id FROM group_seeker_animals)",
                      (time.time() - config.GROUP_DAYS * 86400,)).rowcount
    if n:
        print(f"[group_records] deleted {n} expired seekers", flush=True)
