import sqlite3
import threading
import time
from contextlib import contextmanager

from config import DB_PATH

_lock = threading.Lock()

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('lost','found')),
    species TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'processing',   -- processing | open | resolved
    created_at REAL NOT NULL,
    resolved_at REAL,
    event_date TEXT,              -- when lost / found
    area TEXT,                    -- public, approximate (street / neighbourhood)
    where_now TEXT,               -- found animals: where the animal is now
    description TEXT,
    name TEXT,                    -- animal's name (lost)
    chip TEXT,
    contact_name TEXT,
    contact_phone TEXT,
    contact_email TEXT,
    contact_public INTEGER NOT NULL DEFAULT 0,
    consent_at REAL NOT NULL,
    token TEXT NOT NULL UNIQUE,   -- secret management link
    note TEXT                     -- processing warnings (e.g. no animal detected)
);
CREATE TABLE IF NOT EXISTS photos (
    id TEXT PRIMARY KEY,          -- random uuid, also the file name
    report_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    detected INTEGER NOT NULL DEFAULT 0,
    embedder TEXT,
    embedding BLOB
);
CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY,
    lost_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    found_id INTEGER NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
    score REAL NOT NULL,
    ai_verdict TEXT,              -- same | different | unsure
    ai_note TEXT,
    owner_answer TEXT,            -- yes | no
    finder_answer TEXT,           -- yes | no  (agrees to share contact)
    created_at REAL NOT NULL,
    UNIQUE (lost_id, found_id)
);
CREATE TABLE IF NOT EXISTS messages (  -- "Contact us" form; seen by the admins only
    id INTEGER PRIMARY KEY,
    created_at REAL NOT NULL,
    lang TEXT,
    body TEXT NOT NULL,
    reply_to TEXT                 -- e-mail or phone for an answer, optional
);
-- Posts published elsewhere (Instagram, Facebook, Telegram channels, other sites), sent to the bot by volunteers.
-- Not reports: nobody on this site wrote them, so no contacts, no answers, no matches table; only a link out.
-- Stored: link, its source, lost/found, species, place, the animal's embedding and perceptual hash. No picture
-- (not even the cut-out animal), no text of the post, no names or phone numbers.
CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('lost','found')),
    species TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'processing',   -- processing | open
    url TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,         -- "Instagram", "Facebook", "Telegram @channel", a site's host
    area TEXT,
    created_at REAL NOT NULL,
    added_by INTEGER              -- Telegram chat of the volunteer: answers go there, /ukloni checks it
);
CREATE TABLE IF NOT EXISTS post_photos (
    id TEXT PRIMARY KEY,          -- random uuid, the file names in POST_DIR
    post_id INTEGER NOT NULL REFERENCES posts(id) ON DELETE CASCADE,
    detected INTEGER NOT NULL DEFAULT 0,
    embedder TEXT,
    embedding BLOB,
    hash BLOB
);
-- Items of sites read automatically (feeds.py): each is looked at once, whatever came of it, so a post an admin
-- deleted, or a picture without an animal, is not fetched again at the next poll.
CREATE TABLE IF NOT EXISTS feed_items (
    source TEXT NOT NULL,         -- feeds.FEEDS key
    ext_id TEXT NOT NULL,         -- the item's id on that site
    state TEXT NOT NULL,          -- open | home | old | no_animal | dup | repost | error
    kind TEXT,
    post_id INTEGER REFERENCES posts(id) ON DELETE SET NULL,
    seen_at REAL NOT NULL,
    PRIMARY KEY (source, ext_id)
);
-- Lookalike pairs with posts from elsewhere, for the admins (/admin): post - post of the other kind, or report - post.
-- Report - report pairs are the matches table. key: "p12-r45", the lost side first; kept once, whatever the verdict.
CREATE TABLE IF NOT EXISTS post_pairs (
    id INTEGER PRIMARY KEY,
    key TEXT NOT NULL UNIQUE,
    lost_post INTEGER REFERENCES posts(id) ON DELETE CASCADE,
    lost_report INTEGER REFERENCES reports(id) ON DELETE CASCADE,
    found_post INTEGER REFERENCES posts(id) ON DELETE CASCADE,
    found_report INTEGER REFERENCES reports(id) ON DELETE CASCADE,
    species TEXT,
    score REAL NOT NULL,
    created_at REAL NOT NULL,
    verdict TEXT                  -- NULL: not looked at | same | no (an admin's call)
);
-- Answers of volunteer coordinators to the questionnaire /anketa/<key> (survey.py); read and deleted in /admin/anketa
CREATE TABLE IF NOT EXISTS survey (
    key TEXT PRIMARY KEY,         -- one of config.SURVEY_KEYS: the secret part of the link
    answers TEXT NOT NULL,        -- JSON {question id: answer}
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    done_at REAL                  -- pressed "send": answers are complete
);
-- What the admins did, shown at the bottom of /admin and kept ADMIN_LOG_DAYS: who, what, on which numbers.
-- No personal data of visitors: no phone, place, text, no survey key (it is the secret part of a link).
CREATE TABLE IF NOT EXISTS admin_log (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    actor TEXT NOT NULL,          -- "web" (/admin: Basic auth has no user name) | "tg:<chat id>" (admin or volunteer)
    action TEXT NOT NULL,         -- delete_reports | pause | open | pair_same | pair_no | pair_reset | delete_post
                                  -- | delete_message | delete_survey (i18n key "log_<action>")
    target TEXT                   -- the numbers acted on: "#45, #46"
);
-- Animals of volunteer groups that keep their own database (group_api.py): the group's id for the animal,
-- lost/found, species, the embeddings of its photos; since 14.12.2026 also cleaned photos (files in
-- group_api.PHOTO_ROOT), a description (may hold the owner's contacts), an area and a link (MIGRATIONS).
CREATE TABLE IF NOT EXISTS group_animals (
    id INTEGER PRIMARY KEY,
    grp TEXT NOT NULL,            -- the group: a name from config.GROUP_API_KEYS
    ext_id TEXT NOT NULL,         -- the group's own id of the animal
    kind TEXT NOT NULL,           -- lost | found
    species TEXT NOT NULL,        -- dog | cat | other
    photos INTEGER NOT NULL,
    detected INTEGER NOT NULL,    -- 1: the detector found the animal on at least one photo
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (grp, ext_id)
);
CREATE TABLE IF NOT EXISTS group_vectors (
    animal_id INTEGER NOT NULL REFERENCES group_animals(id) ON DELETE CASCADE,
    embedding BLOB NOT NULL,
    embedder TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_group_vectors ON group_vectors(animal_id);
-- The group's own records kept here since 15.12.2026 (group_records.py; Andrey, 14.12.2026: the group's main database
-- moves to this server). Owners and others looking for an animal ("seekers") live in a table of their own, never as
-- columns of group_animals. Expiry: GROUP_DAYS after the last change, once no animal is linked (group_records.cleanup).
CREATE TABLE IF NOT EXISTS group_seekers (
    id INTEGER PRIMARY KEY,
    grp TEXT NOT NULL,
    name TEXT,
    phone TEXT,                   -- as typed (up to 30)
    phone_digits TEXT,            -- normalized digits for search and de-duplication ("0641234567")
    telegram TEXT,
    note TEXT,
    status TEXT NOT NULL DEFAULT 'searching',   -- searching | found | stopped
    created_by TEXT NOT NULL,     -- a volunteer's name or group_records.API
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_group_seekers ON group_seekers(grp, phone_digits);
-- A seeker looks for these lost animals (zero or more; an animal may have several seekers).
CREATE TABLE IF NOT EXISTS group_seeker_animals (
    seeker_id INTEGER NOT NULL REFERENCES group_seekers(id) ON DELETE CASCADE,
    animal_id INTEGER NOT NULL REFERENCES group_animals(id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    PRIMARY KEY (seeker_id, animal_id)
);
CREATE INDEX IF NOT EXISTS ix_group_seeker_animals ON group_seeker_animals(animal_id);
-- A found animal shown to a seeker, and what came of it; optionally from the card of which lost animal.
CREATE TABLE IF NOT EXISTS group_showings (
    id INTEGER PRIMARY KEY,
    grp TEXT NOT NULL,
    seeker_id INTEGER NOT NULL REFERENCES group_seekers(id) ON DELETE CASCADE,
    animal_id INTEGER NOT NULL REFERENCES group_animals(id) ON DELETE CASCADE,   -- the found animal
    lost_id INTEGER REFERENCES group_animals(id) ON DELETE SET NULL,
    result TEXT NOT NULL,         -- no | maybe | yes
    note TEXT,
    who TEXT NOT NULL,            -- who recorded it last
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE (seeker_id, animal_id)
);
CREATE INDEX IF NOT EXISTS ix_group_showings ON group_showings(animal_id);
-- What changed, when, by whom. An event names every record it concerns (a showing: the showing, its seeker and its
-- found animal; a link: the seeker and the animal) and goes away with any of them.
CREATE TABLE IF NOT EXISTS group_history (
    id INTEGER PRIMARY KEY,
    grp TEXT NOT NULL,
    animal_id INTEGER REFERENCES group_animals(id) ON DELETE CASCADE,
    seeker_id INTEGER REFERENCES group_seekers(id) ON DELETE CASCADE,
    showing_id INTEGER REFERENCES group_showings(id) ON DELETE CASCADE,
    what TEXT NOT NULL,           -- created | status | name | phone | telegram | note | link | unlink | showing | ...
    old TEXT,                     -- shortened to group_records.HISTORY_TEXT
    new TEXT,
    who TEXT NOT NULL,            -- a volunteer's name as typed (not checked) or group_records.API
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_group_history_a ON group_history(animal_id);
CREATE INDEX IF NOT EXISTS ix_group_history_s ON group_history(seeker_id);
CREATE INDEX IF NOT EXISTS ix_group_history_w ON group_history(showing_id);
-- Who may open /grupa (group_login.py, 15.12.2026): volunteers by their Telegram account. Coordinators come from
-- config.GROUP_COORDINATORS (their row is made at their first login), the others from a coordinator's one-time invite.
CREATE TABLE IF NOT EXISTS group_members (
    tg_id INTEGER PRIMARY KEY,    -- Telegram user id (also the private chat with the bot)
    grp TEXT NOT NULL,
    name TEXT NOT NULL,           -- Telegram first + last name, as of the last login: "who" in the history
    username TEXT,                -- Telegram @username without "@", lower case, as of the last login
    role TEXT NOT NULL,           -- coord | member
    lang TEXT,                    -- the bot's messages to them
    invited_by INTEGER,           -- tg_id of the coordinator whose invite they used
    created_at REAL NOT NULL,
    last_seen REAL
);
CREATE TABLE IF NOT EXISTS group_invites (    -- one-time, deleted when used or expired
    code TEXT PRIMARY KEY,
    grp TEXT NOT NULL,
    created_by INTEGER NOT NULL REFERENCES group_members(tg_id) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
-- A browser waiting for its login: the code goes into the t.me link, the secret (only its hash here) stays in a
-- cookie of that browser, so the link alone, forwarded or copied, logs nobody in.
CREATE TABLE IF NOT EXISTS group_logins (
    code TEXT PRIMARY KEY,
    secret_hash TEXT NOT NULL UNIQUE,
    device TEXT,                  -- "Chrome, Android", shown in the bot before "yes, it is me"
    tg_id INTEGER,                -- set once the member pressed "yes"
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS group_sessions (
    id INTEGER PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    grp TEXT NOT NULL,
    tg_id INTEGER REFERENCES group_members(tg_id) ON DELETE CASCADE,   -- NULL: logged in with the group's password
    device TEXT,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    last_seen REAL
);
CREATE INDEX IF NOT EXISTS ix_reports_open ON reports(status, kind, species);
"""


def connect():
    c = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


@contextmanager
def tx():
    with _lock:
        c = connect()
        try:
            yield c
            c.commit()
        finally:
            c.close()


# Columns added after the first release, per table; created in place on existing databases.
MIGRATIONS = {
    "reports": {
        "maps_url": "TEXT",  # optional Google Maps link the author pasted
        "lang": "TEXT",      # language the report was posted in: e-mails are sent in it
        "tg_code": "TEXT",   # random code in the t.me/<bot>?start= link (not the management token)
        "tg_chat_id": "INTEGER",  # Telegram chat that gets notifications, after the author pressed Start
        "speaks": "TEXT",    # languages the author speaks, codes from config.SPOKEN ("sr,en"); shown in matches
    },
    "photos": {
        "hash": "BLOB",      # perceptual hashes (imaging.photo_hash) to spot a photo copied from another report
        "box_frac": "REAL",  # share of the photo taken by the detected animal (crop box): "take it closer" hint
    },
    "messages": {
        "report_id": "INTEGER",  # set when the message is a complaint about a report ("Report a problem")
        "post_id": "INTEGER",    # ... or about a post from elsewhere
    },
    "matches": {
        "same_photo": "INTEGER",  # 1: both reports use the same picture, likely taken from the site (scam risk)
    },
    "posts": {
        "hint": "TEXT",  # what to type in the source site's own search to find the post (the animal's name)
    },
    "group_animals": {
        "stored": "INTEGER NOT NULL DEFAULT 0",  # cleaned photos kept on disk (1..stored.jpg); 0 before 14.12.2026
        "description": "TEXT",  # the group's text as sent (contacts too), shown to the group only
        "area": "TEXT",         # part of town, no exact address
        "link": "TEXT",         # https link to the group's own record
        "status": "TEXT",       # group_records.STATUSES[kind]; NULL (rows before 15.12.2026): the kind's first one
        "place": "TEXT",        # a found animal: where it is now (a shelter, foster care...), typed in /grupa
        "keeper": "TEXT",       # a found animal: contact of the volunteer who knows where it is (/grupa)
        "sex": "TEXT",          # male | female; NULL: unknown (Andrey and the group, 16.12.2026)
        "post": "INTEGER NOT NULL DEFAULT 0",  # 1: a post from elsewhere, only its link and embeddings (18.12.2026)
    },
}


def init():
    with tx() as c:
        c.executescript(SCHEMA)
        for table, cols in MIGRATIONS.items():
            have = {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
            for col, typ in cols.items():
                if col not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")


def now():
    return time.time()


def log_admin(actor: str, action: str, ids=()):
    """One line in admin_log. Call it outside another db.tx() (the lock is not re-entrant)."""
    with tx() as c:
        c.execute("INSERT INTO admin_log (at, actor, action, target) VALUES (?, ?, ?, ?)",
                  (now(), actor, action, ", ".join(f"#{i}" for i in sorted(ids)) or None))
