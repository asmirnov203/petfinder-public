import os

DATA_DIR = os.environ.get("DATA_DIR", "/data")
PHOTO_DIR = os.path.join(DATA_DIR, "photos")
DB_PATH = os.path.join(DATA_DIR, "petfinder.db")

SITE_NAME = os.environ.get("SITE_NAME", "Pronađi ljubimca")
BASE_URL = os.environ.get("BASE_URL", "http://localhost:8000").rstrip("/")
# Who is legally responsible for the data (the partner association). Shown on the privacy page.
CONTROLLER_NAME = os.environ.get("CONTROLLER_NAME", "[ime rukovaoca]")
CONTROLLER_CONTACT = os.environ.get("CONTROLLER_CONTACT", "[e-mail rukovaoca]")

EMBEDDER = (os.environ.get("EMBEDDER") or "dinov3").lower()  # "or": an empty EMBEDDER= means the default too
TOP_K = int(os.environ.get("TOP_K", "10"))
# Matches below this cosine similarity are not shown at all (tune after testing).
MIN_SCORE = float(os.environ.get("MIN_SCORE", "0.0"))

# Similarity labels per model and species, calibrated with eval/eval_reid.py (MacBook M1, 13.12.2026):
# HIGH ~ score that only 1 in 1000 wrong animals reaches (wrong_p999), MID ~ 1 in 100 (wrong_p99),
# measured with up to 3 owner photos as on the site. Dogs: street dogs (MPDD), cats: Cat-Faces-Identification.
# Different animals of the same species look more alike to the models for cats than for dogs,
# so cats need higher thresholds. "other" species use the stricter of the two.
CALIBRATION = {
    "dinov2": {"dog": (0.71, 0.60), "cat": (0.85, 0.74)},
    "clip": {"dog": (0.87, 0.83), "cat": (0.91, 0.86)},
    "megadescriptor-b": {"dog": (0.65, 0.51), "cat": (0.66, 0.55)},
    "dinov3": {"dog": (0.73, 0.64), "cat": (0.82, 0.76)},
    # not calibrated: on an 8 GB MacBook it ran out of memory; rough guess
    "megadescriptor": {"dog": (0.60, 0.45), "cat": (0.60, 0.45)},
}
# Optional manual override for all species (leave empty to use CALIBRATION)
_HIGH_ENV, _MID_ENV = os.environ.get("HIGH_SCORE"), os.environ.get("MID_SCORE")


# Sites whose photos the group's tab "From other sites" (/grupa/sajtovi) shows from their own servers, links to
# their posts: allowed in img-src of that page only (Andrey, 16.12.2026; docs/features/group-api.md).
EXT_SITES = ("https://pomoc.vmtech.rs", "https://baric-nestale-sape.anjica-loncar.chatgpt.site")
EXT_PAIRS_FILE = "ext_pairs.json"  # in DATA_DIR: made by eval/ext_pairs_export.py

# The look by eye at 16.12.2026 (docs/features/group-api.md): true pairs stood 1st-4th among the nearest at
# similarity 0.45-0.72, mostly under the "medium" threshold. So the nearest LOOK_TOP dogs or cats of the other
# kind are at least "medium" when their similarity is at least LOOK_FLOOR.
LOOK_TOP = 3
LOOK_FLOOR = 0.40
# The description as an optional factor on /grupa/sajtovi (Andrey, 16.12.2026; eval/text_signs.py, measured on the pairs
# found by eye: no real pair had a contradiction, the same breed helped with the rare ones). Added to the similarity
# when the volunteer turns it on; the pairs of each level are then ordered by the sum.
TEXT_WEIGHTS = {"colour_contra": -0.10, "breed_contra": -0.10, "breed_agree": 0.05}


def thresholds(species: str) -> tuple[float, float]:
    """(high, mid) similarity thresholds for the labels and e-mail alerts."""
    cal = CALIBRATION.get(EMBEDDER, {"dog": (0.75, 0.6), "cat": (0.75, 0.6)})
    if species in cal:
        hi, mid = cal[species]
    else:
        hi, mid = max(cal["dog"][0], cal["cat"][0]), max(cal["dog"][1], cal["cat"][1])
    return float(_HIGH_ENV or hi), float(_MID_ENV or mid)


# Copied photo (see imaging.same_picture): besides the perceptual hashes, a crop similarity this high also means
# the same picture; it adds cropped and rotated copies. Measured with eval on DogReID (phone photos), MPDD and cats
# (13.12.2026): different animals reach at most 0.89 (dinov2) / 0.86 (dinov3); different photos of one animal stay
# below these thresholds except frames of one video. Models not listed: hashes only.
SAME_PHOTO_COS = {"dinov2": 0.98, "dinov3": 0.97}.get(EMBEDDER)

# A match on the same microchip number gets this score: above any picture similarity (max 1.0),
# so it is listed first, labelled separately and always triggers an e-mail.
CHIP_SCORE = 2.0
CHIP_MIN_DIGITS = 9   # ISO chips have 15 digits, older ones 9-10

# Optional second opinion from an external vision model: none | anthropic | gemini | openai
VERIFY_PROVIDER = os.environ.get("VERIFY_PROVIDER", "none").lower()
VERIFY_MODEL = os.environ.get("VERIFY_MODEL", "")
VERIFY_TOP_N = int(os.environ.get("VERIFY_TOP_N", "5"))
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "")

# E-mail notifications (optional). Without SMTP the site still works: people keep their private link.
SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", SMTP_USER)
# Mail is sent only with SMTP_HOST set; without it the pages promise no e-mails (Telegram is the channel then).
MAIL_ON = bool(SMTP_HOST)

# Printable A4 flyers (/letak, /r/<token>/letak): off for now (Andrey, 13.12.2026: to be reworked separately;
# a lost-pet flyer printed the author's phone by default). FLYERS=1 turns them back on: links and pages.
FLYERS = os.environ.get("FLYERS", "0") == "1"

# Pause for new reports (button on /admin): while this file exists, the site takes no new reports, and everything else
# (matching, answers, contacts, flyers, deleting, search by photo, adding photos to a report) keeps working.
# A file in the data folder, so the setting survives restarts and deploys.
PAUSE_FILE = os.path.join(DATA_DIR, "intake_paused")


def intake_paused() -> bool:
    return os.path.exists(PAUSE_FILE)


def set_intake_paused(on: bool):
    """Switched from /admin and from the Telegram bot (/pauza, /otvori: admins and the groups' coordinators)."""
    if on:
        open(PAUSE_FILE, "a").close()
    elif intake_paused():
        os.remove(PAUSE_FILE)


# The site closed for viewing (Andrey, 15.12.2026, instead of Caddy's site password): every page answers "closed for
# now" (503), except these. Switched in the bot (/zatvori_sajt, /otvori_sajt: admins and coordinators); survives a
# restart and a deploy.
CLOSED_FILE = os.path.join(DATA_DIR, "site_closed")
OPEN_WHEN_CLOSED = ("/grupa", "/api/", "/static/", "/health", "/admin")


def site_closed() -> bool:
    return os.path.exists(CLOSED_FILE)


def set_site_closed(on: bool):
    if on:
        open(CLOSED_FILE, "a").close()
    elif site_closed():
        os.remove(CLOSED_FILE)

# Telegram bot for notifications (optional): token from @BotFather
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
# Alerts for the site's admins (new messages and complaints, copied photos, errors, restarts, failed backups):
# their Telegram chat IDs, comma-separated. An admin gets the ID by sending /id to the bot.
# The alerts hold no personal data (no message text, no contacts), only what happened and a link to /admin.
ADMIN_TG_CHAT_IDS = [int(x) for x in os.environ.get("ADMIN_TG_CHAT_IDS", "").replace(" ", "").split(",") if x.lstrip("-").isdigit()]
ADMIN_LANG = os.environ.get("ADMIN_LANG", "sr")
ADMIN_ALERTS_PER_HOUR = int(os.environ.get("ADMIN_ALERTS_PER_HOUR", "30"))  # a flood of spam must not flood the admins

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

# Posts published elsewhere (Instagram, Facebook groups, Telegram channels, other sites): volunteers send a link and a
# screenshot to the bot, the site shows the cut-out animal with a link to the post to the people whose animal looks
# alike (private page, search by photo). Who may send them: the admins and these chats (comma-separated chat IDs,
# /id in the bot). The screenshot itself is seen by the admins only.
# Questionnaire for volunteer coordinators (/anketa/<key>): secret keys, comma separated, 16+ characters each
SURVEY_KEYS = [k for k in os.environ.get("SURVEY_KEYS", "").replace(" ", "").split(",") if len(k) >= 16]
# Photo matching for volunteer groups that keep their own database (group_api.py, /api/v1): "name:key,name2:key2",
# each key 32+ characters. The group sends us photos of its animals and gets back which of its animals look alike;
# we keep only the embeddings under its own ids, never a photo, a name, a phone or a place.
GROUP_API_KEYS = {n: k for n, _, k in (e.partition(":") for e in os.environ.get("GROUP_API_KEYS", "").replace(" ", "").split(","))
                  if n and len(k) >= 32}
GROUP_PHOTO_HOSTS = {h for h in os.environ.get("GROUP_PHOTO_HOSTS", "ik.imagekit.io").replace(" ", "").split(",") if h}
GROUP_REQUESTS_PER_HOUR = int(os.environ.get("GROUP_REQUESTS_PER_HOUR", "1200"))
GROUP_DAYS = int(os.environ.get("GROUP_DAYS", "120"))  # an embedding not updated for this long is deleted
GROUP_MAX_PHOTOS = 5
GROUP_MAX_MB = 10
# The group's web pages (group_web.py, /grupa): "name:password,...", login = the group's name, one password per group,
# separate from its API key; 16+ characters, a shorter one switches the group off. Empty: /grupa answers 404.
GROUP_WEB_PASSWORDS = {n: p for n, _, p in (e.partition(":") for e in os.environ.get("GROUP_WEB_PASSWORDS", "").replace(" ", "").split(","))
                       if n and len(p) >= 16}
# Login to /grupa through the Telegram bot (group_login.py; Andrey, 15.12.2026): "name:nick1/nick2/...,name2:...", the
# group's coordinators by Telegram username (or numeric user id), with or without "@". They log in with the bot and
# invite the others with one-time links. A group named here has /grupa even without a password; the password, if
# set too, still works until it is taken out of GROUP_WEB_PASSWORDS.
GROUP_COORDINATORS = {n: {x.lstrip("@").lower() for x in v.split("/") if x.lstrip("@")}
                      for n, _, v in (e.partition(":") for e in os.environ.get("GROUP_COORDINATORS", "").replace(" ", "").split(","))
                      if n and v.strip("/@")}
GROUP_SESSION_DAYS = int(os.environ.get("GROUP_SESSION_DAYS", "30"))  # a browser logged in with Telegram stays in


def group_web_on() -> bool:
    return bool(GROUP_WEB_PASSWORDS or GROUP_COORDINATORS)
VOLUNTEER_TG_CHAT_IDS = [int(x) for x in os.environ.get("VOLUNTEER_TG_CHAT_IDS", "").replace(" ", "").split(",") if x.lstrip("-").isdigit()]
POST_DIR = os.path.join(DATA_DIR, "posts")   # not under PHOTO_DIR: /p/<id>.jpg must never serve a screenshot
POST_DAYS = int(os.environ.get("POST_DAYS", "60"))
POST_TOP_K = int(os.environ.get("POST_TOP_K", "5"))  # posts shown on a private page
POST_PHOTOS = 3


# Sites read automatically (feeds.py), comma-separated keys of feeds.FEEDS ("nestale"); empty: none. Only what the
# site's robots.txt allows, or what its people agreed to. Stored: link, lost/found, species, settlement, the animal's
# embedding; never the picture, not even the cut-out animal: the site shows the link only.
FEEDS = [x for x in os.environ.get("FEEDS", "").replace(" ", "").split(",") if x]
FEED_POLL_MIN = int(os.environ.get("FEED_POLL_MIN", "15"))
FEED_NESTALE_URL = os.environ.get("FEED_NESTALE_URL", "https://baric-nestale-sape.anjica-loncar.chatgpt.site").rstrip("/")


def may_add_posts(chat_id: int) -> bool:
    return chat_id in ADMIN_TG_CHAT_IDS or chat_id in VOLUNTEER_TG_CHAT_IDS

# Data retention (days)
OPEN_REPORT_DAYS = int(os.environ.get("OPEN_REPORT_DAYS", "120"))
RESOLVED_REPORT_DAYS = int(os.environ.get("RESOLVED_REPORT_DAYS", "30"))
MESSAGE_DAYS = int(os.environ.get("MESSAGE_DAYS", "90"))  # "Contact us" messages
ADMIN_LOG_DAYS = int(os.environ.get("ADMIN_LOG_DAYS", "180"))  # what the admins did (db.admin_log)
MESSAGES_PER_IP_PER_HOUR = int(os.environ.get("MESSAGES_PER_IP_PER_HOUR", "5"))

# Suggestions for the "where" field, so people write place names the same way.
# Change for another area: PLACES="Naselje 1,Naselje 2,..."
PLACES = [p.strip() for p in os.environ.get(
    "PLACES",
    "Barič,Obrenovac,Zabrežje,Zvečka,Mislođin,Rvati,Belo Polje,Krtinska,Urovci,Jasenak,Draževac,Umka,Ostružnica",
).split(",") if p.strip()]

# Languages a person can tick in the form ("Languages you speak"); the other side of a match sees them.
# Codes need spk_<code> texts in i18n.py.
# Languages a report author can tick (Andrey, 14.12.2026: only these three, for ease of talking). The labels of the
# earlier choices (spk_uk, spk_de, ...) stay in i18n, so reports that already have them still show them.
SPOKEN = ("sr", "en", "ru")

MAX_PHOTOS = 3
# The private page asks for a closer photo when the detected dog or cat (crop box with its margin) takes less than
# this share of the picture in every photo of the report. DogReID, DINOv3, 1 owner photo (13.12.2026): the right dog
# is in the top 5 for 28% of owner photos below 8% of the frame, 43% above (11-17% below 3%); 14% of photos are below.
SMALL_ANIMAL_FRAC = 0.08
MAX_UPLOAD_MB = 15
# Limits per hour (Andrey, 13.12.2026). Per address (IP): only new reports count here. A mobile operator may put
# hundreds of people behind one address, so it is kept generous; the per-phone limits below catch one person.
UPLOADS_PER_IP_PER_HOUR = int(os.environ.get("UPLOADS_PER_IP_PER_HOUR", "30"))
# /admin: after ADMIN_MAX_FAILS wrong passwords from one IP within ADMIN_FAIL_WINDOW seconds, that IP gets 429 for the
# rest of the window (even with the right password, or guessing would go on); a right password before that clears it.
ADMIN_MAX_FAILS = int(os.environ.get("ADMIN_MAX_FAILS", "5"))
ADMIN_FAIL_WINDOW = int(os.environ.get("ADMIN_FAIL_WINDOW", "300"))
# Search by photo and "lost your link" have their own counter, so people who only search do not use up the reports'.
SEARCHES_PER_IP_PER_HOUR = int(os.environ.get("SEARCHES_PER_IP_PER_HOUR", "20"))
# Per phone number, however it is written. Shelters and volunteers post many found animals, so "found" gets more.
LOST_PER_PHONE_PER_HOUR = int(os.environ.get("LOST_PER_PHONE_PER_HOUR", "5"))
FOUND_PER_PHONE_PER_HOUR = int(os.environ.get("FOUND_PER_PHONE_PER_HOUR", "10"))
# "Report received" and "your links" mails to one address per day
MAILS_PER_ADDRESS_PER_DAY = int(os.environ.get("MAILS_PER_ADDRESS_PER_DAY", "5"))
# "A similar animal appeared" e-mails to one report per day; later ones that day go to Telegram only (the matches are
# on the private page anyway). Keeps a busy report or a flood of fake reports from eating the mail budget.
# The texts promise "at most twice a day" (i18n email_hint, mail_limit_*): change them together with this number.
MATCH_MAILS_PER_REPORT_PER_DAY = int(os.environ.get("MATCH_MAILS_PER_REPORT_PER_DAY", "2"))
# All mail in 24 hours (Gmail allows ~500): match alerts stop at the first number, everything at the second
MAIL_BULK_PER_DAY = int(os.environ.get("MAIL_BULK_PER_DAY", "350"))
MAIL_PER_DAY = int(os.environ.get("MAIL_PER_DAY", "450"))
# Photo decoding / model runs for web requests at the same time (each can take a few hundred MB of RAM)
HEAVY_JOBS = int(os.environ.get("HEAVY_JOBS", "2"))
# Reports waiting for processing (their photos sit in RAM, up to ~25 MB each); beyond this new ones are asked to retry
MAX_QUEUE = int(os.environ.get("MAX_QUEUE", "60"))
