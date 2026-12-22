"""Offline account-routing invariant for release and local health. Does not run a client or read a login.

Run with the packaged interpreter and -I -B. Uses real client installations for component
selection, historical on-disk selections for migration, and this tree's actual panel and router.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import secrets
import sys
import tempfile


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def check(folder):
    resources = Path(__file__).resolve().parent
    sys.path.insert(0, str(resources))
    os.environ["TAKO_HOME"] = str(folder)
    import brain
    import desktop_ai
    import office
    import provider

    require(brain.FILE.parent == folder, "runtime")
    require(not (resources / "QwenLogin.command").exists(), "old_helper")
    panel = (resources / "side.html").read_text()
    require(all(term not in panel for term in ("/setup/qwen-login", "在终端登录 Qoder", "使用 Qoder 登录和积分")), "old_ui")
    local = office.installed()
    require("qwenwork" not in local and not (resources / "qwenwork.py").exists(), "desktop_isolation")
    for profile in ({}, {"profile": "desktop"}, {"profile": "shared"}):
        brain.save({"kind": "acp", "agent": "qwenwork", **profile})
        previous = brain.FILE.read_bytes()
        real = office.current()
        require(office.selection_problem() and real["profile"] == "legacy", "legacy")
        require(office.brain_runtime(None).found["id"] == "blocked", "legacy_fallback")
        try:
            office.command(real, tools=True)
        except office.RuntimeErrorCode:
            pass
        else:
            raise ValueError("legacy_cli")
        require(previous == brain.FILE.read_bytes(), "migration_write")
    require("/setup/scan" in panel and "desktop_state" in panel, "scan_ui")
    binding = {"salt": secrets.token_hex(32), "account": secrets.token_hex(32)}
    office.save("qwenwork", desktop_ai.PROFILE, binding=binding)
    require(desktop_ai.bound(brain.current()) and not office.selection_problem(), "client_binding")
    require(isinstance(office.brain_runtime(None), desktop_ai.Runtime), "client_runtime")
    try:
        office.command(office.current(), tools=False)
    except office.RuntimeErrorCode:
        pass
    else:
        raise ValueError("desktop_cli")
    for name in ("workbuddy", "qoder"):
        office.save(name)
        runtime = office.brain_runtime(None)
        require(isinstance(runtime, office.AcpRuntime) and runtime.found["id"] == name, "local_runtime")
        if name not in local:
            continue
        argv, env, root = office.command(office.current(), tools=False)
        if name == "qoder":
            require(root == office.QODER_HOME and env["QODER_CONFIG_DIR"] == env["QODERCN_CONFIG_DIR"] == str(root), "qoder_profile")
            path = Path(argv[0]).resolve(strict=True)
            require((path.is_relative_to(office.QODER_HOME.resolve() / "bin")
                     or path.is_relative_to(office.QODER_APP.resolve() / "Contents/Resources/bin"))
                    and "QwenWorkCN.app" not in path.parts, "qoder_binary")
        else:
            require(Path(argv[0]).resolve(strict=True).is_relative_to(office.WORKBUDDY_APP.resolve())
                    and Path(argv[1]).resolve(strict=True).is_relative_to(office.WORKBUDDY_APP.resolve())
                    and root.parent == folder and env["CODEBUDDY_CONFIG_DIR"] == str(root), "workbuddy_binary")
    for name, spec in provider.PRESETS.items():
        brain.save({"kind": "provider", "preset": name, "base_url": provider.PRESETS["qwen" if name != "qwen" else "kimi"]["base_url"]})
        require(provider.current()["base_url"] == spec["base_url"], "provider_origin")
    return {"independent": True, "desktop": True, "legacy": 3, "local_clients": sorted(set(local) & {"qoder", "workbuddy"}),
            "provider_count": len(provider.PRESETS), "relay_enabled": False}


if __name__ == "__main__":
    try:
        with tempfile.TemporaryDirectory(prefix="tako-accounts-") as path:
            print(json.dumps(check(Path(path))))
    except Exception as exc:
        # Fixed diagnostic only. No paths, account information or subprocess output.
        print(json.dumps({"independent": False, "error": type(exc).__name__}))
        raise SystemExit(1)
