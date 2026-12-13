"""Tako's tools as a stdio MCP server, for an office agent that is Tako's brain (`office.py`).

The agent starts this once per session. It knows nothing itself: every list and call goes back to the brain through a socket only the
owner can open, with the token that session was given, and the brain answers as it answers Codex. Standard library only.
"""
import json
import math
import os
import re
import socket
import sys
import threading

SOCKET, TOKEN = os.environ.get("TAKO_TOOLS_SOCKET", ""), os.environ.get("TAKO_TOOLS_TOKEN", "")
MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
VERSIONS = [MODERN, *LEGACY]
PREFIX = "io.modelcontextprotocol/"
VERSION, CAPABILITIES = PREFIX + "protocolVersion", PREFIX + "clientCapabilities"
LABEL = r"[a-zA-Z](?:[a-zA-Z0-9-]*[a-zA-Z0-9])?"
META_KEY = re.compile(rf"(?:{LABEL}(?:\.{LABEL})*/)?(?:[a-zA-Z0-9](?:[a-zA-Z0-9_.-]*[a-zA-Z0-9])?)?")
INFO = {"name": "tako", "version": "1"}
writing = threading.Lock()
pending = set()


def send(message):
    with writing:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", **message}, allow_nan=False) + "\n")
        sys.stdout.flush()
        pending.discard(message.get("id"))


def error(ident, code=-32602, message="Invalid params", **data):
    detail = {"code": code, "message": message}
    if data:
        detail["data"] = data
    send({"error": detail, **({"id": ident} if ident is not None else {})})


def reply(ident, modern, result):
    if modern:
        result = {**result, "resultType": "complete", "_meta": {PREFIX + "serverInfo": INFO}}
    send({"id": ident, "result": result})


def ask(question):
    """One question to the brain; a call can take as long as the owner takes to answer a card."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        if question["op"] == "list":
            connection.settimeout(5)
        connection.connect(SOCKET)
        connection.sendall(json.dumps({"token": TOKEN, **question}, ensure_ascii=False).encode() + b"\n")
        received = bytearray()
        while not received.endswith(b"\n"):
            chunk = connection.recv(1 << 20)
            if not chunk:
                break
            received += chunk
    if not received.endswith(b"\n"):
        raise ValueError
    answer = json.loads(received)
    if not isinstance(answer, dict):
        raise ValueError
    return answer


def matches(value, schema):
    """Only the schema vocabulary of the built-in tools in prompts.py and codex_tools.py."""
    kind = schema.get("type")
    if "enum" in schema and value not in schema["enum"]:
        return False
    if kind == "object":
        fields = schema.get("properties", {})
        return (isinstance(value, dict) and all(key in value for key in schema.get("required", ()))
                and all(matches(v, fields[k]) if k in fields else schema.get("additionalProperties", True) is True
                        for k, v in value.items()))
    if kind == "array":
        return isinstance(value, list) and all(matches(v, schema["items"]) for v in value)
    if kind == "number":
        return type(value) in (int, float)
    return type(value) is {"integer": int, "string": str, "boolean": bool}.get(kind)


def tool_error(text):
    return {"content": [{"type": "text", "text": text}], "isError": True}


def call(ident, modern, name, arguments):
    try:
        # The session can lose access after tools/list. Never reuse an earlier list or trust a client declaration.
        tools = ask({"op": "list"}).get("tools", [])
        found = [t for t in tools if t["name"] == name]
        if len(found) != 1:
            return error(ident, message="Unknown tool")
        if not matches(arguments, found[0]["inputSchema"]):
            return reply(ident, modern, tool_error("参数和工具说明不符，请按说明检查后重试。"))
        answer = ask({"op": "call", "tool": name, "arguments": arguments})
        if "error" in answer:
            answer = tool_error(answer["error"])
        if not isinstance(answer.get("content"), list):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        answer = tool_error("Tako 那边没有回应。")
    reply(ident, modern, answer)


def valid_metadata(meta):
    caps = meta.get(CAPABILITIES)
    if not isinstance(caps, dict):
        return False
    for key in ("roots", "sampling", "elicitation", "extensions", "experimental"):
        if key in caps and not isinstance(caps[key], dict):
            return False
    for key in ("extensions", "experimental"):
        if any(not isinstance(obj, dict) for obj in caps.get(key, {}).values()):
            return False
    if any("/" not in key or not META_KEY.fullmatch(key) for key in caps.get("extensions", {})):
        return False
    for key, fields in (("sampling", ("context", "tools")), ("elicitation", ("form", "url"))):
        if any(not isinstance(caps.get(key, {}).get(field, {}), dict) for field in fields):
            return False
    if PREFIX + "clientInfo" in meta:
        info = meta[PREFIX + "clientInfo"]
        if not isinstance(info, dict) or not all(isinstance(info.get(k), str) for k in ("name", "version")):
            return False
    return meta.get(PREFIX + "logLevel", "info") in ("debug", "info", "notice", "warning", "error", "critical", "alert", "emergency")


def unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def number(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError
    return value


def main():
    legacy = offered = False
    for line in sys.stdin.buffer:
        try:
            message = json.loads(line.decode("utf-8"), object_pairs_hook=unique, parse_float=number, parse_constant=number)
        except (ValueError, RecursionError):
            error(None, -32700, "Parse error")
            continue
        if isinstance(message, dict) and "id" not in message:
            # Only a client accepting a proposed legacy downgrade needs to confirm it.
            if (offered and message.get("jsonrpc") == "2.0" and message.get("method") == "notifications/initialized"
                    and not message.keys() - {"jsonrpc", "method", "params"} and message.get("params", {}) == {}):
                legacy, offered = True, False
            continue  # notifications: nothing to say back
        if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or type(message.get("id")) not in (int, str)
                or not isinstance(message.get("method"), str) or message.keys() - {"jsonrpc", "id", "method", "params"}):
            error(None, -32600, "Invalid request")
            continue
        ident, method, params = message["id"], message["method"], message.get("params", {})
        with writing:
            duplicate = ident in pending
        if duplicate:
            error(None, -32600, "Duplicate request id")
            continue
        meta = params.get("_meta", {}) if isinstance(params, dict) else None
        if (not isinstance(meta, dict) or type(meta.get("progressToken", 0)) not in (int, float, str)
                or any(not META_KEY.fullmatch(k) or k in ("protocolVersion", "clientCapabilities", "clientInfo") for k in meta)):
            error(ident)
            continue
        modern = any(key.startswith(PREFIX) for key in meta)
        if modern:
            version = meta.get(VERSION)
            if not isinstance(version, str) or not version:
                error(ident)
                continue
            if version != MODERN:
                error(ident, -32022, "Unsupported protocol version", supported=VERSIONS, requested=version)
                continue
            if not valid_metadata(meta):
                error(ident)
                continue
        elif method == "initialize":
            wanted = params.get("protocolVersion")
            info = params.get("clientInfo", {})
            if (params.keys() - {"_meta", "clientInfo", "capabilities", "protocolVersion"}
                    or not isinstance(wanted, str) or not wanted.strip() or not isinstance(params.get("capabilities", {}), dict)
                    or not isinstance(info, dict) or not all(isinstance(info.get(k, ""), str) for k in ("name", "version"))):
                error(ident)
                continue
            legacy, offered = wanted in LEGACY, wanted not in LEGACY
            reply(ident, False, {"protocolVersion": wanted if wanted in LEGACY else LEGACY[0],
                                 "capabilities": {"tools": {}}, "serverInfo": INFO})
            continue
        elif not legacy or method == "server/discover":
            error(ident)
            continue

        fields = params.keys() - {"_meta"}
        if method in ("server/discover", "ping") and fields:
            error(ident)
        elif method == "server/discover":
            reply(ident, modern, {"supportedVersions": VERSIONS, "capabilities": {"tools": {}}})
        elif method == "ping":
            reply(ident, modern, {})
        elif method == "tools/list":
            if fields - {"cursor"} or not isinstance(params.get("cursor", ""), str):
                error(ident)
                continue
            try:
                tools = ask({"op": "list"}).get("tools") or []
            except (OSError, ValueError, RecursionError):
                tools = []
            reply(ident, modern, {"tools": tools})
        elif method == "tools/call":
            name, arguments = params.get("name"), params.get("arguments", {})
            if fields - {"name", "arguments"} or not isinstance(name, str) or not name.strip() or not isinstance(arguments, dict):
                error(ident)
            elif len(pending) >= 32:
                error(ident, -32603, "Too many pending calls")
            else:
                pending.add(ident)
                threading.Thread(target=call, args=(ident, modern, name, arguments), daemon=True).start()
        else:
            error(ident, -32601, "Method not found")


if __name__ == "__main__":
    main()
