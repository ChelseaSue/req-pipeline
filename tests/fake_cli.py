"""Stand-in for the claude / codex CLIs so run_agent can be tested without real model calls.

Usage: python fake_cli.py <claude|codex> [real CLI args...]
Behaviour is chosen by environment variables:
  FAKE_MODE   ok | badschema | notjson | crash | sleep | flaky | quota | model
  FAKE_DATA   JSON returned as the structured result (default {"ok": true})
  FAKE_SLEEP  seconds to sleep in "sleep" mode (default 60)
  FAKE_STATE  file used by "flaky" mode: first call crashes, second succeeds
It also echoes the length of the prompt read from stdin, so tests can check stdin handling.
"""
import json
import os
import subprocess
import sys
import time

cli = sys.argv[1]
args = sys.argv[2:]
mode = os.environ.get("FAKE_MODE", "ok")
data = json.loads(os.environ.get("FAKE_DATA", '{"ok": true}'))
prompt = sys.stdin.buffer.read().decode("utf-8")                       # blocks until stdin is closed, like codex does


def emit(obj):
    print(json.dumps(obj, ensure_ascii=False), flush=True)


if mode == "flaky":
    state = os.environ["FAKE_STATE"]
    if not os.path.exists(state):
        open(state, "w").close()
        mode = "crash"
    else:
        mode = "ok"

if cli == "claude":
    emit({"type": "system", "subtype": "init", "session_id": "fake-session"})
    emit({"type": "assistant", "message": {"content": [{"type": "text", "text": f"prompt_len={len(prompt)}"}]}})
    emit({"type": "assistant", "message": {"content": [{"type": "text", "text": f"proxy={os.environ.get('HTTPS_PROXY')}"}]}})
else:
    emit({"type": "thread.started", "thread_id": "fake-thread"})
    emit({"type": "turn.started"})

if mode == "crash":
    print("fake crash", file=sys.stderr)
    sys.exit(3)
if mode in ("quota", "model"):
    msg = ("You've hit your usage limit. Try again later." if mode == "quota" else
           "The 'gpt-6.3-astra' model is not supported when using Codex with a ChatGPT account.")
    if cli == "claude":
        emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": msg})
    else:
        emit({"type": "turn.failed", "error": {"message": msg}})
    sys.exit(1)
if mode == "sleep":
    # spawn a grandchild too, so the test can check the whole tree gets killed
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    with open(os.environ.get("FAKE_CHILD_PID", os.devnull), "w") as f:
        f.write(str(child.pid))
    time.sleep(float(os.environ.get("FAKE_SLEEP", "60")))

if mode == "badschema":
    data = {"unexpected": 1}
text = "this is not json" if mode == "notjson" else json.dumps(data, ensure_ascii=False)

if cli == "claude":
    result = {"type": "result", "subtype": "success", "is_error": False, "result": text,
              "session_id": "fake-session", "usage": {"input_tokens": 1}, "total_cost_usd": 0.0}
    if mode not in ("notjson", "badschema"):
        result["structured_output"] = data
    emit(result)
else:
    out = args[args.index("-o") + 1]
    with open(out, "w", encoding="utf-8") as f:
        f.write(text)
    emit({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}})
