"""Settings for running the site locally on scratch data. Nothing leaves this machine: no mail, no Telegram, no
outside AI, no feeds. The model comes from the local Hugging Face cache; only if it is not there yet, HF_TOKEN is
taken from .env (never printed).

.venv/bin/python tests/local_env.py COMMAND [ARGS...]    run a command with these settings (tests/run_all.sh)
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = {"dinov3": "models--facebook--dinov3-vitb16-pretrain-lvd1689m", "dinov2": "models--facebook--dinov2-base"}
OFF = ["TELEGRAM_BOT_TOKEN", "ADMIN_TG_CHAT_IDS", "VOLUNTEER_TG_CHAT_IDS", "SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD",
       "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "FEEDS", "SURVEY_KEYS", "SITE_PASSWORD_HASH"]


def apply(env=os.environ):
    env["EMBEDDER"] = (env.get("EMBEDDER") or "dinov3").lower()
    env.update(TZ="Europe/Belgrade", VERIFY_PROVIDER="none", **{k: "" for k in OFF})
    hub = os.path.join(env.get("HF_HOME") or os.path.expanduser("~/.cache/huggingface"), "hub")
    model = MODELS.get(env["EMBEDDER"])
    if model and os.path.isdir(os.path.join(hub, model)):
        env["HF_HUB_OFFLINE"] = "1"
    elif not env.get("HF_TOKEN") and os.path.isfile(os.path.join(ROOT, ".env")):
        for line in open(os.path.join(ROOT, ".env"), encoding="utf-8"):
            if line.startswith("HF_TOKEN="):
                env["HF_TOKEN"] = line.split("=", 1)[1].strip()
    return env


if __name__ == "__main__":
    apply()
    os.execvp(sys.argv[1], sys.argv[1:])
