"""Start a packaged build's web UI and check that it serves its pages.

    python scripts/smoke_portable.py dist/BACnetTools-Portable/python.exe dist/BACnetTools-Portable/bacnet-tools.pyz
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


def fetch(url: str, deadline: float) -> bytes:
    while True:
        try:
            with urllib.request.urlopen(url, timeout=5) as res:
                return res.read()
        except urllib.error.HTTPError:
            raise
        except OSError:  # still starting
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)


def main(cmd: list[str]) -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with tempfile.TemporaryDirectory() as home:
        env = {**os.environ, "BACNET_TOOLS_HOME": home}
        proc = subprocess.Popen([*cmd, "ui", "--http-port", str(port)], env=env,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 30
            for path, expected in (("/", b"<html"), ("/app.js", b"apiFetch"), ("/styles.css", b"{"), ("/api/token", b"token")):
                body = fetch(f"http://127.0.0.1:{port}{path}", deadline)
                if expected not in body:
                    raise SystemExit(f"{path}: unexpected content")
                print(f"{path}: ok ({len(body)} bytes)")
        finally:
            proc.kill()
            proc.wait()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
