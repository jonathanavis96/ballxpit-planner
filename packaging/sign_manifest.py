"""Write and sign the self-update manifest (helper.json) for a built ballxpit-helper.exe. Run by the release workflow.

    HELPER_UPDATE_SIGNING_KEY=<base64 of the 32-byte Ed25519 seed> \\
        python packaging/sign_manifest.py dist/ballxpit-helper.exe 0.2.6 dist/helper.json

The key is the GitHub Actions secret HELPER_UPDATE_SIGNING_KEY; it is read from the environment and never written or
printed. Needs the `cryptography` package (the workflow installs it; the helper itself never needs it). Before writing,
the manifest is checked the way the helper will check it (helper.update.parse_manifest against helper.update's
PUBLIC_KEYS), so a release signed with a key the helper does not trust fails here, not on players' PCs.
"""
import base64
import datetime
import hashlib
import json
import os
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from helper import update  # noqa: E402

URL = "https://ballxpit.alldonesites.com/download/ballxpit-helper.exe"


def build(exe, version, seed, url=URL, now=None):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    update.vtuple(version)
    data = open(exe, "rb").read()
    sha, size = hashlib.sha256(data).hexdigest(), len(data)
    sig = Ed25519PrivateKey.from_private_bytes(seed).sign(update.message(version, sha, size))
    published = (now or datetime.datetime.now(datetime.timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"version": version, "url": url, "sha256": sha, "size": size, "published": published,
            "signature": base64.b64encode(sig).decode()}


def main(argv):
    if len(argv) != 3:
        raise SystemExit("usage: sign_manifest.py EXE VERSION OUT.json")
    exe, version, out = argv
    key = os.environ.get("HELPER_UPDATE_SIGNING_KEY", "").strip()
    if not key:
        raise SystemExit("sign_manifest: HELPER_UPDATE_SIGNING_KEY is not set (the repository's Actions secret)")
    try:
        seed = base64.b64decode(key, validate=True)
    except ValueError:
        raise SystemExit("sign_manifest: HELPER_UPDATE_SIGNING_KEY is not base64")
    if len(seed) != 32:
        raise SystemExit("sign_manifest: HELPER_UPDATE_SIGNING_KEY must be a 32-byte Ed25519 seed")
    m = build(exe, version.lstrip("v"), seed)
    raw = (json.dumps(m, indent=1) + "\n").encode()
    try:
        update.parse_manifest(raw)
    except update.UpdateError as e:
        raise SystemExit(f"sign_manifest: the helper would refuse this manifest: {e}")
    with open(out, "wb") as f:
        f.write(raw)
    print(f"sign_manifest: {out} v{m['version']} {m['size']} bytes sha256 {m['sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
