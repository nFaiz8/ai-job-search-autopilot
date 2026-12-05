"""Stands in for `claude -p` in tests. Behaviour is chosen by FAKE_CLAUDE_MODE."""
import json
import os
import re
import sys
import time

prompt = sys.argv[sys.argv.index("-p") + 1]
out = re.search(r"Write your result as JSON to: (.+)", prompt).group(1).strip()
mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
if mode == "sleep":
    time.sleep(10)
if mode == "grandchild":
    import subprocess
    gc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    with open(os.environ["FAKE_CLAUDE_PIDFILE"], "w") as f:
        f.write(str(gc.pid))
    time.sleep(60)
if mode == "fail":
    sys.exit(3)
if mode == "apierror":                 # claude 2.1.301: a warning on stderr, the real failure in the JSON result
    print("Ignoring 20 permissions.allow entries from .claude/settings.json: this workspace has not been trusted.",
          file=sys.stderr)
    print(json.dumps({"is_error": True, "result": "API Error: Can't reach the API server (ENOTFOUND)"}))
    sys.exit(1)
if mode != "nofile":
    payload = os.environ.get("FAKE_CLAUDE_PAYLOAD", '{"ok": true}')
    with open(out, "w") as f:
        f.write(payload if mode != "badjson" else "{not json")
    if mode == "badutf8":
        with open(out, "wb") as f:
            f.write(b"\xff\xfe")
print(json.dumps({"result": "done", "total_cost_usd": 0.01, "is_error": mode == "iserror",
                  "allowed": sys.argv[sys.argv.index("--allowedTools") + 1:],
                  "model": sys.argv[sys.argv.index("--model") + 1], "effort": sys.argv[sys.argv.index("--effort") + 1]}))
