"""Prepare the two upload assets for an existing PySufler portable ZIP."""

import argparse
import base64
import getpass
import hashlib
import json
from pathlib import Path
import sys
from zipfile import ZipFile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from pysufler.updates import MANIFEST, SIGNATURE, signed_manifest, version


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--key", required=True, type=Path, help="Local Ed25519 PEM or .dpapi file outside the source tree")
    parser.add_argument("--initialize-key", action="store_true", help="Create a new Windows user-bound .dpapi key")
    parser.add_argument("--output", required=True, type=Path, help="A new local output directory")
    parser.add_argument("--notes", type=Path, help="UTF-8 release notes")
    args = parser.parse_args()
    key_path = args.key.resolve()
    if key_path.is_relative_to(ROOT) or args.key.is_symlink() or (key_path.exists() and key_path.stat().st_size > 8192):
        parser.error("Use a local signing key outside the source tree.")
    if args.output.exists():
        parser.error("Choose a new output directory.")
    with ZipFile(args.archive) as archive:
        identity = archive.getinfo("_internal/build-info.json")
        if identity.file_size > 8192 or "PySufler.exe" not in archive.namelist():
            parser.error("This archive has no valid PySufler build identity.")
        release = json.loads(archive.read(identity).decode("utf-8-sig"))["version"]
    version(release)
    with args.archive.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    data = {"app": "PySufler", "version": release, "package": args.archive.name,
            "sha256": checksum, "size": args.archive.stat().st_size}
    if args.notes:
        data["notes"] = args.notes.read_text(encoding="utf-8-sig")
    raw = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    if args.initialize_key:
        if sys.platform != "win32" or key_path.suffix.casefold() != ".dpapi" or key_path.exists():
            parser.error("Choose a new Windows DPAPI file for the signing key.")
        from config_manager import _dpapi_protect
        key = Ed25519PrivateKey.generate()
        sealed = _dpapi_protect(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                 serialization.NoEncryption()).decode("ascii"))
        with key_path.open("x", encoding="ascii") as storage:
            storage.write(sealed)
    if key_path.suffix.casefold() == ".dpapi":
        from config_manager import _dpapi_unprotect
        pem = _dpapi_unprotect(key_path.read_text(encoding="ascii")).encode("ascii")
    else:
        pem = key_path.read_bytes()
    try:
        key = serialization.load_pem_private_key(pem, password=None)
    except TypeError:
        key = serialization.load_pem_private_key(pem, password=getpass.getpass("Signing key passphrase: ").encode("utf-8"))
    if not isinstance(key, Ed25519PrivateKey):
        parser.error("The signing key must be Ed25519.")
    signature = base64.b64encode(key.sign(raw)) + b"\n"
    signed_manifest(raw, signature, key.public_key())
    args.output.mkdir()
    (args.output / MANIFEST).write_bytes(raw)
    (args.output / SIGNATURE).write_bytes(signature)
    print("Trusted Ed25519 public key:", key.public_key().public_bytes_raw().hex())


if __name__ == "__main__":
    main()
