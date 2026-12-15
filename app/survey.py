"""Our proposal for the volunteers' sorting station (their brief "Сортировочная для животных: проблемы для MVP",
13.12.2026: five problems, each with our solution, time to a first version and what stays manual) and the few points
that change how we set it up (/anketa/<key>). Russian only: it is written for Russian-speaking volunteers and is not
linked from the site (the key is in SURVEY_KEYS). Answers are saved as the person types and can be read and deleted
in /admin/anketa.

A second page, the supplement ("extra"), keeps what we proposed before the brief and does not contradict it (what
happens when an owner is found, the staff page in detail) with its own questions. SURVEY_KEYS: "key" opens the main
page, "key=extra" the supplement; each key keeps its own answers.

Each question: (id, type, text, options, hint). Types: short (one line), text (several lines), one (radio),
many (check boxes). one/many also get a free comment field <id>_note ("other", details)."""
from __future__ import annotations

import json

import config
import db

# Under the proposal: one opinion on the whole of it
OPINION = ("ok", "one", "Подходит ли такое решение в целом?",
           ["Да", "Да, но кое-что изменить", "Нет"], "В комментарии — что изменить или чего не хватает")

# Only what changes how we build it; everything else we decide ourselves
ASK = [
    ("n1", "short", "Сколько человек в штабе и сколько волонтёров в поле?", [], "например: 5 в штабе, 12 в поле"),
    ("n2", "short", "Сколько примерно в день найденных животных и объявлений о пропаже?", [], ""),
    ("n3", "one", "Все ли в штабе и в поле пользуются Telegram?",
     ["Все", "Почти все", "Нет — нужен другой способ"], "Если нет — напишите, чем пользуются"),
    ("n4", "text", "Как называются ваши 7 статусов пути животного?", [],
     "Схема из вашего текста до нас не дошла. Можно просто списком через запятую"),
    ("n5", "one", "Кто решает «к хозяину или на передержку»?",
     ["Один дежурный в штабе", "Любой из штаба", "Координатор"], "Тому бот и будет присылать карточку найденной собаки"),
    ("n6", "one", "Где штаб будет сравнивать фото?", ["На телефоне", "На компьютере", "И там, и там"], ""),
    ("n7", "one", "Есть ли уже собранные объявления о пропаже (скриншоты, ссылки, таблица)?",
     ["Да, много", "Немного", "Нет"], "Если есть — загрузим их разом, чтобы поиск сразу работал"),
    ("n8", "one", "Кто связывается с хозяином?",
     ["Любой из штаба", "Один ответственный на каждого хозяина", "Тот, кто нашёл объявление"], ""),
    ("n9", "one", "Как задаётся срок передержки?", ["Число дней", "Конкретная дата", "По-разному"],
     "В комментарии — за сколько дней напоминать о замене"),
    ("n10", "one", "Группа как-то оформлена?",
     ["Зарегистрированное udruženje или фонд", "Работаем при приюте или организации", "Неформальная группа"],
     "Если оформлена — вашу организацию можно будет упомянуть на странице"),
    ("n11", "one", "Готовы ли 2–3 человека попробовать первую версию 14 декабря?", ["Да", "Позже", "Пока нет"], ""),
    ("n12", "text", "Любые дополнительные замечания, комментарии или предложения", [], ""),
]

# The supplement: only what neither contradicts the brief nor repeats the main page
# One "is it needed" under each part of the supplement (no question on the whole: the parts cover it)
NEEDED = ["Нужно", "Не нужно", "Нужно, но с изменениями"]
PARTS_EXTRA = [
    ("x1", "one", "Нужна ли вам ссылка для хозяина?", NEEDED, "В комментарии — что изменить"),
    ("x2", "one", "Нужно ли так, когда хозяин нашёлся?", NEEDED, "В комментарии — что изменить"),
    ("x3", "one", "Нужна ли страница штаба в таком виде?", NEEDED, "В комментарии — что изменить"),
]
ASK_EXTRA = [  # checked against the main page's ASK (14.12.2026): nothing asked twice
    ("s1", "one", "Где сейчас ведётся учёт животных — у кого какое и до какого срока?",
     ["Одна общая Google-таблица", "Файл Excel у одного человека", "Несколько таблиц у разных людей"],
     "Животных перенесём сами за один раз (волонтёров, как вы и хотели, вносите вручную). "
     "Если можно — пришлите Андрею заголовки столбцов, без данных"),
    ("s2", "one", "Кто видит телефоны хозяев?",
     ["Все волонтёры", "Штаб и тот, кто добавил объявление", "Только штаб"], ""),
    ("s5", "one", "Как часто в объявлении нет телефона, а только аккаунт в Instagram или Facebook?",
     ["Редко", "Примерно в половине объявлений", "Чаще всего"],
     "Если часто — карточку хозяина можно будет найти и по аккаунту, а не только по номеру"),
    ("s4", "many", "Через что вы чаще всего пишете хозяевам?",
     ["Viber", "WhatsApp", "SMS", "Директ в Instagram", "Messenger в Facebook"],
     "Под это подготовим готовый текст на сербском со ссылкой"),
    ("s8", "one", "Откроют ли сербы ссылку, пришедшую с незнакомого номера?",
     ["Да, скорее откроют", "Сначала надо написать пару слов или позвонить, потом прислать ссылку",
      "Нет — лучше присылать фото"], ""),
    ("s3", "one", "Кто звонит хозяину, когда он ответил «Moj je!»?",
     ["Тот, кто ведёт этого хозяина", "Тот, у кого животное", "Хозяину сразу даём номер того, у кого животное"], ""),
    ("s6", "one", "Нужно ли пристройство домашних животных, чья прежняя семья больше не может их держать?",
     ["Нужно", "Не нужно", "Позже"], "Бездомные с пометкой «можно забрать» уже есть в основном предложении"),
    ("s7", "text", "Любые дополнительные замечания, комментарии или предложения", [], ""),
]

SURVEYS = {  # variant -> (template, questions inside the proposal, questions at the end)
    "main": ("survey.html", [OPINION], ASK),
    "extra": ("survey_extra.html", PARTS_EXTRA, ASK_EXTRA),
}
MAX_LEN = 5000


def questions(variant: str) -> dict:
    _tpl, head, ask = SURVEYS[variant]
    return {q[0]: q for q in head + ask}


def variant(key: str):
    """Which page a key opens ("main" / "extra"), or None for an unknown key."""
    for entry in config.SURVEY_KEYS:
        k, _, v = entry.partition("=")
        if k == key and len(k) >= 16:
            v = v or "main"
            return v if v in SURVEYS else None
    return None


def key_ok(key: str) -> bool:
    return variant(key) is not None


def load(key: str):
    """(answers dict, row) or ({}, None)."""
    with db.tx() as c:
        r = c.execute("SELECT * FROM survey WHERE key=?", (key,)).fetchone()
    return (json.loads(r["answers"]) if r else {}), r


def answered(answers: dict, qs: dict) -> int:
    return sum(1 for qid in qs if answers.get(qid) or answers.get(qid + "_note"))


def clean(form, qs: dict) -> dict:
    """Only known questions; one -> one of its options, many -> its options, text trimmed."""
    out = {}
    for qid, kind, _text, options, _hint in qs.values():
        if kind == "many":
            v = [o for o in form.getlist(qid) if o in options]
        elif kind == "one":
            v = form.get(qid) if form.get(qid) in options else ""
        else:
            v = (form.get(qid) or "").strip()[:MAX_LEN]
        if v:
            out[qid] = v
        if kind in ("one", "many"):
            note = (form.get(qid + "_note") or "").strip()[:MAX_LEN]
            if note:
                out[qid + "_note"] = note
    return out


def save(key: str, form, done: bool = False) -> tuple[dict, bool]:
    """Stores the whole form (it is always sent whole). Returns (answers, first save ever)."""
    answers = clean(form, questions(variant(key)))
    t = db.now()
    with db.tx() as c:
        first = c.execute("SELECT 1 FROM survey WHERE key=?", (key,)).fetchone() is None
        c.execute("INSERT INTO survey (key, answers, created_at, updated_at, done_at) VALUES (?,?,?,?,?) "
                  "ON CONFLICT(key) DO UPDATE SET answers=excluded.answers, updated_at=excluded.updated_at, "
                  "done_at=COALESCE(excluded.done_at, survey.done_at)",
                  (key, json.dumps(answers, ensure_ascii=False), t, t, t if done else None))
    return answers, first


def all_rows():
    with db.tx() as c:
        rows = c.execute("SELECT * FROM survey ORDER BY updated_at DESC").fetchall()
    # (row, answers, variant, its questions); answers of a key no longer in SURVEY_KEYS are shown with the main ones
    out = []
    for r in rows:
        v = variant(r["key"]) or "main"
        out.append((r, json.loads(r["answers"]), v, questions(v)))
    return out


def delete(key: str) -> bool:
    with db.tx() as c:
        return c.execute("DELETE FROM survey WHERE key=?", (key,)).rowcount > 0
