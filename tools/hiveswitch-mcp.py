#!/usr/bin/env python3
"""hiveswitch MCP server (fork addition, v1.2.0): stdlib-only, stdio, newline-delimited JSON-RPC 2.0.

Proxies the local hiveswitch API (127.0.0.1, port from HIVESWITCH_API_PORT, default 40210).
If HIVESWITCH_AGENT_TOKEN is set it is sent as X-HS-Token on /control calls.

Example MCP client config:
  {
    "mcpServers": {
      "hiveswitch": {
        "command": "python3",
        "args": ["/path/to/hiveswitch/tools/hiveswitch-mcp.py"],
        "env": {"HIVESWITCH_API_PORT": "40210", "HIVESWITCH_AGENT_TOKEN": "optional"}
      }
    }
  }
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

PORT = int(os.environ.get("HIVESWITCH_API_PORT") or 40210)
BASE = "http://127.0.0.1:%d" % PORT
TOKEN = os.environ.get("HIVESWITCH_AGENT_TOKEN") or ""
PROTOCOL = "2024-11-05"

TOOLS = [
    ("hiveswitch_status", "Full hiveswitch state (/status): current coin, paused, overrides, banned, last decision.", {}),
    ("hiveswitch_profit", "Profit ranking text (/profit).", {}),
    ("hiveswitch_history", "Profitability history (/history).", {"coin": "optional coin ticker"}),
    ("hiveswitch_switch", "Force a switch to a coin now.", {"coin": "coin ticker, required"}),
    ("hiveswitch_pause", "Pause switching (mining continues on the current coin).", {}),
    ("hiveswitch_resume", "Resume switching after a pause.", {}),
    ("hiveswitch_set", "Set a runtime override (threshold_pct, confirm_minutes, min_hold_minutes, power_cost).",
     {"key": "override key, required", "value": "value, required"}),
    ("hiveswitch_ban", "Runtime-ban a coin (never switch to it until unbanned).", {"coin": "coin ticker, required"}),
    ("hiveswitch_unban", "Lift a runtime ban.", {"coin": "coin ticker, required"}),
    ("hiveswitch_bench", "Queue a benchmark (/bench).", {"coin": "optional coin ticker (all coins if omitted)"}),
]


def tool_defs():
    out = []
    for name, desc, args in TOOLS:
        props = {}
        for arg, text in args.items():
            props[arg] = {"type": "string" if arg != "value" else "number", "description": text}
        required = [a for a in args if "required" in args[a] or "required" in props[a]["description"]]
        out.append({"name": name, "description": desc,
                    "inputSchema": {"type": "object", "properties": props, "required": required}})
    return out


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # loopback: never via a proxy


def api_get(path, params=None):
    url = BASE + path + (("?" + urllib.parse.urlencode(params)) if params else "")
    with _opener.open(url, timeout=10) as r:
        return r.read().decode("utf-8")


def api_control(params):
    body = json.dumps(params).encode("utf-8")
    req = urllib.request.Request(BASE + "/control", data=body, method="POST",
                                   headers={"Content-Type": "application/json"})
    if TOKEN:
        req.add_header("X-HS-Token", TOKEN)
    with _opener.open(req, timeout=10) as r:
        return r.read().decode("utf-8")


def call_tool(name, args):
    args = args or {}
    if name == "hiveswitch_status":
        return api_get("/status")
    if name == "hiveswitch_profit":
        return api_get("/profit")
    if name == "hiveswitch_history":
        return api_get("/history", {"coin": args["coin"]} if args.get("coin") else None)
    if name == "hiveswitch_switch":
        return api_control({"cmd": "switch", "coin": args.get("coin", "")})
    if name == "hiveswitch_pause":
        return api_control({"cmd": "pause"})
    if name == "hiveswitch_resume":
        return api_control({"cmd": "resume"})
    if name == "hiveswitch_set":
        return api_control({"cmd": "set", "key": args.get("key", ""), "value": args.get("value", "")})
    if name == "hiveswitch_ban":
        return api_control({"cmd": "ban", "coin": args.get("coin", "")})
    if name == "hiveswitch_unban":
        return api_control({"cmd": "unban", "coin": args.get("coin", "")})
    if name == "hiveswitch_bench":
        return api_get("/bench", {"coin": args["coin"]} if args.get("coin") else None)
    raise ValueError("unknown tool %s" % name)


def result_text(text, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def error_resp(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}


def handle(msg):
    if not isinstance(msg, dict):
        return error_resp(None, -32600, "invalid request: expected a JSON-RPC object")
    method = msg.get("method", "")
    if not isinstance(method, str):
        method = ""
    mid = msg.get("id")
    params = msg.get("params") or {}
    if not isinstance(params, dict):
        params = {}
    if method == "notifications/initialized" or method.startswith("notifications/"):
        return None
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": params.get("protocolVersion") or PROTOCOL,
            "capabilities": {"tools": {}}, "serverInfo": {"name": "hiveswitch", "version": "1.2.0"}}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": tool_defs()}}
    if method == "tools/call":
        name = params.get("name", "")
        try:
            text = call_tool(name, params.get("arguments") or {})
            try:
                data = json.loads(text)
                if isinstance(data, dict) and "error" in data:
                    return {"jsonrpc": "2.0", "id": mid, "result": result_text(str(data["error"]), True)}
            except ValueError:
                pass
            return {"jsonrpc": "2.0", "id": mid, "result": result_text(text)}
        except Exception as e:  # an API failure is a tool error, never a crash
            return {"jsonrpc": "2.0", "id": mid, "result": result_text("%s: %s" % (name, e), True)}
    if mid is None:
        return None
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found: %s" % method}}


def handle_line(line):
    """One input line -> a JSON-RPC response dict, or None (blank/notification). Never raises."""
    line = (line or "").strip()
    if not line:
        return None
    try:
        msg = json.loads(line)
    except ValueError as e:
        return error_resp(None, -32700, "parse error: %s" % e)
    if not isinstance(msg, dict):
        return error_resp(None, -32600, "invalid request: expected a JSON-RPC object")
    try:
        return handle(msg)
    except Exception as e:
        return error_resp(msg.get("id"), -32603, str(e))


def main():
    for line in sys.stdin:
        resp = handle_line(line)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
