"""Reject local build paths in the actual downloads, including a reused signed Python."""
import os
from pathlib import Path
import sys
import zipfile


def check(folder):
    if any(p.suffix.lower() == ".app" for p in Path(folder).rglob("*")):
        raise ValueError("loose app bundle in release folder; build inside the temporary stage")
    # A cached interpreter can come from another checkout or account.
    markers = [os.fsencode(root) + b"/" for root in (Path.home(), Path(__file__).resolve().parents[1])]
    markers.append(b"/.build/python/")
    overlap = max(map(len, markers)) - 1
    for name in ("Tako.zip", "Tako-update.zip"):
        with zipfile.ZipFile(Path(folder) / name) as package:
            for entry in package.infolist():
                if any(marker in os.fsencode(entry.filename) for marker in markers):
                    raise ValueError(f"{name}: a file name contains a local build path")
                with package.open(entry) as stream:
                    tail = b""
                    while chunk := stream.read(1024 * 1024):
                        data = tail + chunk
                        if any(marker in data for marker in markers):
                            raise ValueError(f"{name}: a file contains a local build path")
                        tail = data[-overlap:]


if __name__ == "__main__":
    try:
        check(sys.argv[1])
    except (OSError, ValueError, zipfile.BadZipFile) as error:
        sys.exit(f"public check: {error}")
