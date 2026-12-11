#!/usr/bin/env python3
"""Download and verify the pinned sing-box Linux amd64 binary."""

import hashlib
from io import BytesIO
from pathlib import Path
import ssl
import tarfile
from urllib.request import Request, urlopen


VERSION = "1.14.9"
ARCHIVE_URL = (
    "https://github.com/SagerNet/sing-box/releases/download/"
    f"v{VERSION}/sing-box-{VERSION}-linux-amd64.tar.gz"
)
ARCHIVE_SHA256 = "24cadd90f6907ea0c5786a7dd61a3bfc1aa6b6fd0c4455fcf8737b57f6018f33"
BINARY_SHA256 = "82b7f19e7e5b381d317d4396c1e5d7849ac123ba2719ca4feb9cf1a627befc0f"
MEMBER = f"sing-box-{VERSION}-linux-amd64/sing-box"

root = Path(__file__).resolve().parent.parent
target = root / "bin" / "sing-box"
if target.is_file():
    if hashlib.sha256(target.read_bytes()).hexdigest() == BINARY_SHA256:
        target.chmod(0o755)
        print(target)
        raise SystemExit(0)
    target.unlink()

request = Request(ARCHIVE_URL, headers={"User-Agent": "UmeYc-Saibo-VPN build"})
system_ca = Path("/etc/ssl/cert.pem")
ssl_context = ssl.create_default_context(cafile=str(system_ca) if system_ca.is_file() else None)
with urlopen(request, timeout=120, context=ssl_context) as response:
    archive = response.read(64 * 1024 * 1024)
if hashlib.sha256(archive).hexdigest() != ARCHIVE_SHA256:
    raise SystemExit("sing-box archive SHA-256 mismatch")

with tarfile.open(fileobj=BytesIO(archive), mode="r:gz") as bundle:
    member = bundle.getmember(MEMBER)
    if not member.isfile() or member.size > 64 * 1024 * 1024:
        raise SystemExit("unexpected sing-box archive member")
    source = bundle.extractfile(member)
    if source is None:
        raise SystemExit("sing-box archive member is missing")
    binary = source.read()
if hashlib.sha256(binary).hexdigest() != BINARY_SHA256:
    raise SystemExit("sing-box binary SHA-256 mismatch")

target.parent.mkdir(exist_ok=True)
target.write_bytes(binary)
target.chmod(0o755)
print(target)
