"""A claude / codex that only answers what 模型设置 asks: --version, the `initialize` request, `debug models`.
argv: fake_model_cli.py claude|codex <version> [real arguments]"""
import json
import sys

EFFORTS = ["low", "medium", "high", "xhigh", "max"]


def claude_models(version):
    opus = "claude-opus-5-6" if version >= "2.1.358" else "claude-opus-5-5"
    e = {"supportsEffort": True, "supportedEffortLevels": EFFORTS}
    rows = [{"value": "default", "resolvedModel": opus, **e}, {"value": "opus", "resolvedModel": opus, **e},
            {"value": "sonnet", "resolvedModel": "claude-sonnet-5-5", **e},
            {"value": "claude-haiku-4-5-20251001", "resolvedModel": "claude-haiku-4-5-20251001"},
            {"value": "claude-opus-4-6", "resolvedModel": "claude-opus-4-6", "supportsEffort": True,
             "supportedEffortLevels": ["low", "medium", "high", "max"]}]
    return rows + ([{"value": "claude-opus-5-5", "resolvedModel": "claude-opus-5-5", **e}] if opus.endswith("6") else [])


def codex_models():
    def row(slug, vis="list", up=None, efforts=EFFORTS):
        return {"slug": slug, "visibility": vis, "upgrade": up,
                "supported_reasoning_levels": [{"effort": x, "description": ""} for x in efforts]}
    return [row("gpt-6.3-astra", efforts=[*EFFORTS, "ultra"]), row("gpt-6.2-astra"), row("gpt-reserve", "hide"),
            row("gpt-5.6-sol", "hide", {"model": "gpt-6.2-sol"}), row("gpt-6.2-sol")]


if __name__ == "__main__":
    cli, version, *args = sys.argv[1:]
    if args == ["--version"]:
        print(f"{version} (Claude Code)" if cli == "claude" else f"codex-cli {version}")
    elif args == ["debug", "models"]:
        print(json.dumps({"models": codex_models()}))
    elif "stream-json" in args:
        req = json.loads(sys.stdin.readline())
        print(json.dumps({"type": "system", "subtype": "hook"}), flush=True)
        print(json.dumps({"type": "control_response", "response": {
            "subtype": "success", "request_id": req["request_id"], "response": {"models": claude_models(version)}}}), flush=True)
        sys.stdin.read()                      # a real one stays until it is ended
