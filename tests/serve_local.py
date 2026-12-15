"""Start the site locally on fresh scratch data (never the live data): for tests and the preview (.claude/launch.json).

.venv/bin/python tests/serve_local.py [PORT] [DATA_DIR]    default: port 8000, a new folder under /tmp
The data folder must be new or empty. Password for /admin here: local-test-only; group "volonteri" for /grupa: local-group-test.
(Python, not a shell script: macOS does not let the preview's shell read files in ~/Documents.)
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import local_env  # noqa: E402

port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
data = os.path.abspath(sys.argv[2]) if len(sys.argv) > 2 else tempfile.mkdtemp(prefix="pf-local.", dir="/tmp")
os.makedirs(data, exist_ok=True)
if os.listdir(data):
    sys.exit(f"serve_local: {data} is not empty")
os.makedirs(os.path.join(data, "photos"))
local_env.apply()
os.environ.update(DATA_DIR=data, BASE_URL=f"http://127.0.0.1:{port}", ADMIN_PASSWORD="local-test-only")  # pragma: allowlist secret
# A volunteer group for trying /api/v1 and /grupa here: login volonteri, password local-group-test, API key local-group-key-...
os.environ.setdefault("GROUP_API_KEYS", "volonteri:local-group-key-for-tests-only-0000")  # pragma: allowlist secret
os.environ.setdefault("GROUP_WEB_PASSWORDS", "volonteri:local-group-test")  # pragma: allowlist secret
print(f"serve_local: http://127.0.0.1:{port}, data in {data}", flush=True)
os.chdir(os.path.join(local_env.ROOT, "app"))
os.execv(sys.executable, [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port),
                          "--workers", "1", "--no-access-log"])
