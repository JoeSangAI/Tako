"""Turns pieces of a class's sound into words on this Mac, in whatever language is being spoken.

Reads one path per line on stdin and answers with one JSON line each. Runs in the Python that has Whisper,
which is not the one the server runs in. Each piece is deleted once read: the words stay, the sound does not.
Strictly offline: only models already on this Mac are used, and nothing is ever downloaded.
"""
import contextlib
import hashlib
import json
import os
import re
import socket
import sys
from pathlib import Path

# Whisper and what it loads must not find Tako's modules beside this file.
sys.path[:] = [entry for entry in sys.path if Path(entry or ".").resolve() != Path(__file__).resolve().parent]
# Set before any model library is imported: they read these once, on import.
os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_DATASETS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")

import numpy as np  # noqa: E402

MODELS = ("small", "base", "tiny")  # the best one already on this Mac


def stay_offline():
    """A second lock behind the flags above: this process opens no internet connection from Python."""
    def guarded(real):
        def call(sock, *args):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                raise OSError("the listening worker is offline")
            return real(sock, *args)
        return call

    def no_lookup(*args, **kwargs):
        raise OSError("the listening worker is offline")

    for name in ("connect", "connect_ex", "sendto"):
        setattr(socket.socket, name, guarded(getattr(socket.socket, name)))
    socket.getaddrinfo = no_lookup


def intact(path, expected):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest() == expected


def load_whisper():
    """(name, transcribe) for the best cached model whose checksum holds, or None. Loaded by path, so never fetched."""
    folder = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "whisper"
    try:
        import whisper
    except Exception:
        return None
    for name in MODELS:
        path = folder / f"{name}.pt"
        try:
            # Whisper's own download address carries the checksum of each model.
            if not path.is_file() or not intact(path, whisper._MODELS[name].split("/")[-2]):
                continue
            model = whisper.load_model(str(path), device="cpu")
        except Exception:
            continue

        def transcribe(audio, previous, model=model):
            # The end of the last piece helps with names and terms, and keeps it in the same language.
            result = model.transcribe(audio, fp16=False, initial_prompt=previous[-200:] or None, condition_on_previous_text=False, no_speech_threshold=0.5)
            text = " ".join(s["text"].strip() for s in result["segments"] if s.get("no_speech_prob", 0) < 0.8).strip()
            return text, result.get("language", "")

        return name, transcribe
    return None


def local_qwen(folder):
    """Whether this folder is a complete Qwen3-ASR that brings no code of its own."""
    config = json.loads((folder / "config.json").read_text())
    if config.get("model_type") != "qwen3_asr" or any(folder.rglob("*.py")):
        return False
    for file in folder.glob("*config*.json"):
        if {"auto_map", "model_file"} & set(json.loads(file.read_text())):
            return False
    index = folder / "model.safetensors.index.json"
    weights = ([folder / name for name in set(json.loads(index.read_text())["weight_map"].values())]
               if index.is_file() else list(folder.glob("*.safetensors")))
    return bool(weights) and all(path.resolve().parent == folder and path.suffix == ".safetensors"
                                 and path.is_file() and path.stat().st_size for path in weights)


def load_qwen():
    """(name, transcribe) for the Qwen3-ASR the owner pointed TAKO_QWEN_ASR_DIR at, or None."""
    chosen = os.environ.get("TAKO_QWEN_ASR_DIR")
    if not chosen:
        return None
    try:
        folder = Path(chosen).expanduser().resolve()
        if not local_qwen(folder):
            return None
        with contextlib.redirect_stdout(sys.stderr):  # stdout is the protocol
            from mlx_audio.stt.utils import load
            model = load(str(folder))
    except Exception:
        return None

    def transcribe(audio, previous):
        with contextlib.redirect_stdout(sys.stderr):
            result = model.generate(audio, language=None, max_tokens=1024)  # None: whatever is being spoken
        text, language = result.text.strip(), getattr(result, "language", None)
        marked = re.match(r"language\s+(\w+)\s*<asr_text>", text)
        if marked:
            text, language = text[marked.end():].strip(), marked.group(1)
        return text, language if isinstance(language, str) and language != "None" else ""

    return "qwen3-asr", transcribe


def main():
    stay_offline()
    qwen = load_qwen()
    engine = qwen or load_whisper()
    print(json.dumps({"ready": engine[0] if engine else ""}), flush=True)
    previous = ""
    for line in sys.stdin:
        path = Path(line.strip())
        try:
            audio = np.fromfile(path, dtype=np.float32)
        finally:
            path.unlink(missing_ok=True)
        if audio.size == 0 or np.sqrt(np.mean(audio ** 2)) < 0.002:  # silence: Whisper makes things up when given nothing
            print(json.dumps({"text": "", "language": "", "model": engine[0] if engine else ""}), flush=True)
            continue
        if qwen and engine is qwen:
            try:
                text, language = engine[1](audio, previous)
            except Exception:  # this piece and the rest of the class go to Whisper
                engine = load_whisper()
            else:
                previous = text or previous
                print(json.dumps({"text": text, "language": language, "model": engine[0]}, ensure_ascii=False), flush=True)
                continue
        if not engine:
            print(json.dumps({"text": "", "language": "", "error": "no_model"}), flush=True)
            continue
        text, language = engine[1](audio, previous)
        previous = text or previous
        print(json.dumps({"text": text, "language": language, "model": engine[0]}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
