"""Protect X progress from readers of shared GitHub Actions caches."""

import base64
import hashlib
import os
import sys

from . import state


def transform(mode, secret):
    path = state.PATH
    if not path.exists():
        return
    raw = path.read_bytes()
    if not secret:  # RSS-only runs have no TwitterAPI.io key.
        if mode == "restore" and not raw.lstrip().startswith(b"{"):
            path.unlink()
        return

    from cryptography.fernet import Fernet, InvalidToken

    key = hashlib.sha256(b"x-radar/cache/v1\0" + secret.encode()).digest()
    cipher = Fernet(base64.urlsafe_b64encode(key))
    if mode == "save":
        path.write_bytes(cipher.encrypt(raw))
    elif mode == "restore":
        try:
            path.write_bytes(cipher.decrypt(raw))
        except InvalidToken:
            path.unlink()
            print("缓存无法解密，将重新建立基线")


if __name__ == "__main__":
    transform(sys.argv[1], os.environ.get("TWITTERAPI_IO_KEY", "").strip())
