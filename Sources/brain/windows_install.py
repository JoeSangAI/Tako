"""Install the official Windows Codex binary after the owner presses Connect."""
import hashlib
import json
import os
import sysconfig
from pathlib import Path
import tempfile
import tarfile
import shutil
import time
import urllib.request
import urllib.error
import urllib.parse
import ssl


def release_asset(release, platform=None):
    # Match the embedded interpreter, even when running x64 under emulation.
    machine = {"win-amd64": "x86_64", "win-arm64": "aarch64"}.get((platform or sysconfig.get_platform()).lower())
    if not machine:
        raise ValueError("unsupported_windows_architecture")
    name = f"codex-package-{machine}-pc-windows-msvc.tar.gz"
    matches = [entry for entry in release["assets"] if entry.get("name") == name]
    if len(matches) != 1:
        raise ValueError("official_windows_package_unavailable")
    return matches[0]


def install_error(exc):
    """A useful first-run message without logging proxy URLs, credentials or file paths."""
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (403, 429):
            return "GitHub 暂时限制了下载，请稍后重试。"
        return "官方安装包下载失败，请稍后重试。"
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, ssl.SSLCertVerificationError):
        return "无法核对下载站点的证书，已停止安装。请检查系统时间和网络。"
    if isinstance(reason, PermissionError):
        return "当前 Windows 账户没有权限读写或启动这个组件，请检查应用目录权限。"
    if isinstance(reason, ConnectionRefusedError) or getattr(reason, "winerror", 0) == 10061:
        proxy = urllib.request.getproxies().get("https", "")
        try:
            host = urllib.parse.urlsplit(proxy if "://" in proxy else "http://" + proxy).hostname
        except ValueError:
            host = None
        if host in ("localhost", "127.0.0.1", "::1") and not urllib.request.proxy_bypass("api.github.com"):
            return "连接被拒绝。Windows 配置了本机代理，请确认代理正在运行，再点一次登录。"
        return "连不上官方下载站点，请检查网络后重试。"
    if isinstance(reason, TimeoutError):
        return "下载官方组件超时，请检查网络后重试。"
    if isinstance(reason, OSError) and (reason.errno == 28 or getattr(reason, "winerror", 0) == 112):
        return "本机磁盘空间不足，请腾出空间后重试。"
    if isinstance(exc, (ValueError, KeyError, tarfile.TarError)):
        return "没有找到与这台电脑匹配且校验通过的官方安装包，已停止安装。"
    return "Codex 没装上，请检查网络后重试。"


def install(folder):
    folder = Path(folder)
    class HTTPSRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            if not newurl.startswith("https://"):
                raise ValueError("insecure_release_redirect")
            return super().redirect_request(req, fp, code, msg, headers, newurl)
    opener = urllib.request.build_opener(HTTPSRedirect())
    def fetch(url, target):
        began, size = time.monotonic(), 0
        request = urllib.request.Request(url, headers={"User-Agent": "Tako-Windows-installer"})
        with opener.open(request, timeout=30) as response, target.open("wb") as output:
            while block := response.read(65536):
                size += len(block)
                if size > 512 * 1024 * 1024 or time.monotonic() - began > 300:
                    raise TimeoutError("release_download_limit")
                output.write(block)
    with tempfile.TemporaryDirectory() as temporary:
        temporary = Path(temporary)
        fetch("https://api.github.com/repos/openai/codex/releases/latest", temporary / "release.json")
        release = json.loads((temporary / "release.json").read_text(encoding="utf-8"))
        asset = release_asset(release)
        url, digest = asset["browser_download_url"], asset.get("digest", "")
        if not url.startswith("https://github.com/openai/codex/releases/download/") or not digest.startswith("sha256:"):
            raise ValueError("official_release_digest_missing")
        archive = temporary / "codex.tar.gz"
        fetch(url, archive)
        install_archive(folder, archive, release)


def install_archive(folder, archive, release):
    """Only switch to a complete, digest-verified official package."""
    folder = Path(folder)
    asset = release_asset(release)
    digest = asset.get("digest") or ""
    if not asset["browser_download_url"].startswith("https://github.com/openai/codex/releases/download/"):
        raise ValueError("unexpected_release_url")
    with Path(archive).open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if digest != "sha256:" + actual:
        raise ValueError("release_digest_mismatch")
    releases = folder / "releases"
    releases.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=releases) as temporary:
        extracted = Path(temporary) / "unpacked"
        try:
            with tarfile.open(archive) as bundled:
                bundled.extractall(extracted, filter="data")
        except (tarfile.TarError, EOFError) as exc:
            raise ValueError("release_package_incomplete") from exc
        expected = ("codex-package.json", "bin/codex.exe", "bin/codex-code-mode-host.exe",
                    "codex-path/rg.exe", "codex-resources/codex-command-runner.exe",
                    "codex-resources/codex-windows-sandbox-setup.exe")
        if not all((extracted / name).is_file() for name in expected):
            raise ValueError("release_package_incomplete")
        version = str(int(release["id"])) + "-" + sysconfig.get_platform().lower()
        target = releases / version
        if not target.exists():
            shutil.move(str(extracted), str(target))
        if not all((target / name).is_file() for name in expected):
            raise ValueError("installed_package_incomplete")
        pointer = folder / "current.json.new"
        pointer.write_text(json.dumps({"path": f"releases/{version}/bin/codex.exe"}), encoding="utf-8")
        os.replace(pointer, folder / "current.json")
