"""Bring your own key: a model service other than a ChatGPT login, reached through the same Codex.

Codex talks to any service that speaks OpenAI's Responses API; nothing else in Tako changes with it. The key the owner typed in
the panel lives in `brain.json` (0600, `brain.py`) on this Mac and reaches Codex only as an environment variable of its own process.
"""
from __future__ import annotations

import contextlib
import json
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

import brain
from settings import CODEX_LIGHT, CONFIG, LIGHT_MODEL, MODEL, everyday, everyday_codex
ENV = "TAKO_PROVIDER_KEY"
# All of them answer OpenAI's Responses API, which is all Codex speaks. `page` is where the owner makes a key.
# DeepSeek and Qwen were run through Tako's scenes; Kimi and GLM only by their documentation until someone with a key tries.
PRESETS = {
    "deepseek": {"name": "DeepSeek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-flash", "page": "https://platform.deepseek.com/api_keys"},
    "qwen": {"name": "通义千问", "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1", "model": "qwen3.8-flash", "page": "https://bailian.console.aliyun.com/?tab=model#/api-key"},
    "kimi": {"name": "Kimi", "base_url": "https://api.moonshot.cn/v1", "model": "kimi-k3", "page": "https://platform.moonshot.cn/console/api-keys"},
    "glm": {"name": "智谱 GLM", "base_url": "https://open.bigmodel.cn/api/v1", "model": "glm-5.3", "page": "https://open.bigmodel.cn/usercenter/proj-mgmt/apikeys"},
}


def services():
    """What the panel offers, in this order; the last one is any other address that speaks Responses, such as a relay."""
    return [*({"id": key, "name": value["name"], "page": value["page"]} for key, value in PRESETS.items()), {"id": "custom", "name": "其他 / 中转站", "page": ""}]


def _key(found):
    """Typed in the panel, or a line in an env file the owner already keeps (`path#NAME`), read when it is needed."""
    if found.get("key"):
        return found["key"].strip() if isinstance(found["key"], str) else ""
    path, _, name = str(found.get("key_file") or "").partition("#")
    with contextlib.suppress(OSError, ValueError, RuntimeError):
        for line in Path(path).expanduser().read_text().splitlines():
            left, sep, right = line.strip().removeprefix("export ").partition("=")
            if sep and left.strip() == name:
                return right.strip().strip("'\"")
    return ""


def current():
    """The service Tako uses instead of a ChatGPT login, or None. What the panel saved comes before config.json."""
    found = brain.current()
    if found["kind"] != "provider":
        return None
    preset = found.get("preset")
    if preset is not None and (not isinstance(preset, str) or preset not in PRESETS):
        return None
    merged = {**PRESETS.get(preset, {}), **{k: v for k, v in found.items() if v and k != "kind"}}
    if preset:
        # A stale relay URL under a named preset must never receive that service's key.
        merged.update({k: PRESETS[preset][k] for k in ("name", "base_url")})
    if not all(isinstance(merged.get(k), str) and merged[k].strip() for k in ("base_url", "model")):
        return None
    if not _destination(merged["base_url"]):
        return None
    key = _key(merged)
    return {**merged, "key": key if _usable_key(key) else ""}


def model():
    found = current()
    if found:
        return found["model"]
    own = brain.current()  # the owner's Codex: a model named in brain.json, else config.json's
    chosen = (own.get("model") if own["kind"] == "codex" else None) or MODEL
    return everyday_codex(chosen) if everyday() else chosen  # named even when nothing is set, so Codex's own default never decides


def owner_effort():
    """No override on the owner's own Codex. A separate provider keeps its existing budget."""
    own = brain.current()
    if own["kind"] != "codex":
        return "medium" if own["kind"] == "provider" else None
    for effort in (own.get("effort"), CONFIG.get("effort")):
        if effort in ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra", "persistent"):
            return effort
    return None


def light_model():
    found = current()
    if found:
        return found.get("light_model") or found["model"]
    own = brain.current()
    if everyday():  # only a light model the owner named as one; never the main job's by inheritance
        return everyday_codex((own.get("light_model") if own["kind"] == "codex" else None) or CONFIG.get("light_model"), CODEX_LIGHT)
    return (own.get("light_model") or own.get("model") if own["kind"] == "codex" else None) or LIGHT_MODEL


def codex_args(found=None):
    """What the app server is started with: a provider of Tako's own, so the owner's Codex settings stay as they are."""
    found = found or current()
    if not found:
        return []
    values = {"model_provider": "tako", "model_providers.tako.name": found.get("name") or "Tako", "model_providers.tako.base_url": found["base_url"],
              "model_providers.tako.env_key": ENV, "model_providers.tako.wire_api": "responses", "web_search": "disabled"}
    args = []
    for name, value in values.items():
        args += ["-c", f"{name}={json.dumps(value, ensure_ascii=False)}"]
    return args


def codex_env(found=None):
    found = found or current()
    return {ENV: found["key"]} if found and found.get("key") else {}


def _usable_key(value):
    return isinstance(value, str) and bool(value) and all(32 < ord(c) < 127 for c in value)


def _destination(value):
    """One explicit endpoint. Never let pasted credentials, URL expansion or a plain HTTP relay change it."""
    if not value or any(c.isspace() or ord(c) < 32 or c in "\\{}?#" for c in value):
        return False
    try:
        address = urlsplit(value)
        if not address.hostname or address.username is not None or address.port == 0:
            return False
        return address.scheme == "https" or (address.scheme == "http" and address.hostname in ("localhost", "127.0.0.1", "::1"))
    except ValueError:
        return False


def address(base_url):
    """What people paste: a bare host, or the whole chat/completions URL from a relay's page. Codex wants the API root."""
    url = (base_url or "").strip().rstrip("/")
    for tail in ("/chat/completions", "/responses", "/models"):
        url = url.removesuffix(tail)
    if url and "://" not in url:
        url = "https://" + url
    if url.count("/") == 2:  # Only the host: OpenAI-style services and relays serve /v1.
        url += "/v1"
    return url if _destination(url) else ""


def _curl(url, key, body=None):
    """Through the system's curl: it trusts what this Mac trusts (a proxy's certificate in the Keychain), as Codex does and Python's own SSL doesn't.
    The key goes in on stdin, never in an argument another process could see. Returns (status, body); status 0 when nothing answered."""
    if not _usable_key(key) or not _destination(url):
        return 0, ""
    command = ["/usr/bin/curl", "-q", "--globoff", "-sS", "--max-time", "15", "-H", "@-", "-w", "\n%{http_code}"]
    if body is not None:
        command.extend(["-X", "POST", "--data", body])
    command.extend(["--url", url])
    headers = f"Authorization: Bearer {key}\n" + ("Content-Type: application/json\n" if body is not None else "")
    try:
        done = subprocess.run(command, input=headers, capture_output=True, text=True, timeout=20, env=brain.client_env())
    except (OSError, subprocess.SubprocessError):
        return 0, ""
    text, _, code = done.stdout.rpartition("\n")
    return (int(code) if code.isdigit() else 0), text


def check(service, key, base_url="", model=""):
    """Asks the service who this key is, which costs nothing. Returns (what to tell the owner or '', the models it offers).
    A service of the owner's own choosing (a relay) is also asked whether it speaks Responses at all, with an empty request it can only refuse."""
    if (service != "custom" and service not in PRESETS) or not _usable_key(key):
        return "请核对服务商和密钥。", []
    known = PRESETS.get(service)
    name = known["name"] if known else "这个地址"
    root = known["base_url"] if known else address(base_url)
    if not root:
        return "请填写完整的 HTTPS 地址。本机服务也可以用 http://127.0.0.1。", []
    code, body = _curl(f"{root}/models", key)
    if not code:
        return f"连不上{' ' * name[0].isascii()}{name}，检查地址和网络后再试。", []
    if code == 401:
        return "密钥无效或已停用，请确认服务商后重新复制。", []
    if code == 403:
        return "账号没有访问权限，请检查服务商授权和地域。", []
    if code == 402:
        return "请检查服务商账户余额，充值后重试。", []
    if code == 429:
        return "请求过多或额度已用完，请检查配额后再试。", []
    names = []
    with contextlib.suppress(ValueError, AttributeError, TypeError):
        names = sorted(str(m.get("id")) for m in json.loads(body).get("data", []) if m.get("id"))
    if known and code == 200 and not names:
        return f"没能从 {name} 读到模型列表，请检查网络和账号权限后重试。", []
    if code != 200 and known:
        return f"{name} 那边出错了（{code}），稍后再试。", []
    wanted = model.strip() or (known["model"] if known else "")
    if known and names and wanted not in names:
        return f"{name} 没列出 {wanted}。请从这个账号可用的模型中选一个。", names
    if not known:
        answered, _ = _curl(f"{root}/responses", key, "{}")
        if answered in (0, 404, 405, 501):
            return "这个地址不支持 Responses 接口，Tako 用的 Codex 只认它。换一个支持 Responses 的中转站或服务商。", names
        if answered in (401, 403):
            return "无法使用这个密钥，请核对地址和权限。", []
        if answered not in (400, 422):
            return "暂时无法确认模型接口，请检查地址和配额后再试。", []
        if wanted and names and wanted not in names:
            return "这个模型不可用，请重新选择。", names
        if not wanted:
            return ("选一个模型。" if names else "这个地址没列出模型，填上要用的模型名。"), names
    return "", names


def save(service, key, base_url="", model=""):
    """Named services always use their fixed address. Preserve an explicit account-specific model."""
    if service not in PRESETS and (service != "custom" or not address(base_url) or not model.strip()):
        raise ValueError("unknown_service")
    found = {"preset": service, "key": key} if service in PRESETS else {"name": "中转站", "base_url": address(base_url), "model": model.strip(), "key": key}
    if service in PRESETS and model.strip() and model.strip() != PRESETS[service]["model"]:
        found["model"] = model.strip()
    brain.save({"kind": "provider", **found})


def forget():
    brain.leave("provider")
