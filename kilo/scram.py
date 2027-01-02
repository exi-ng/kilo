"""SCRAM-SHA-256 for printable ASCII service credentials (RFC 7677)."""

import base64
import hashlib
import hmac
import re
import secrets


def first(user, password):
    if not all(s.isascii() and s.isprintable() for s in (user, password)):
        raise ValueError("SCRAM requires printable ASCII credentials")
    name = user.replace("=", "=3D").replace(",", "=2C")
    nonce = secrets.token_urlsafe(24)
    return f"n={name},r={nonce}".encode("ascii")


def proof(bare, password, challenge):
    """Return the client-final message and expected server-final message."""
    match = re.fullmatch(rb"r=([!-+\x2d-~]+),s=([A-Za-z0-9+/]+=*),i=([1-9][0-9]{0,6})", challenge)
    if not match:
        raise ValueError("invalid SCRAM challenge")
    nonce, salt, count = match.groups()
    prefix = bare.split(b",r=")[1]
    if not nonce.startswith(prefix) or len(nonce) <= len(prefix):
        raise ValueError("invalid SCRAM nonce")
    if not 4096 <= int(count) <= 1_000_000:
        raise ValueError("unsupported SCRAM iteration count")
    salted = hashlib.pbkdf2_hmac("sha256", password.encode("ascii"),
                                 base64.b64decode(salt, validate=True), int(count))
    final = b"c=biws,r=" + nonce
    transcript = b",".join((bare, challenge, final))
    client_key = hmac.digest(salted, b"Client Key", "sha256")
    signature = hmac.digest(hashlib.sha256(client_key).digest(), transcript, "sha256")
    client_proof = bytes(a ^ b for a, b in zip(client_key, signature))
    server_key = hmac.digest(salted, b"Server Key", "sha256")
    verifier = hmac.digest(server_key, transcript, "sha256")
    return (final + b",p=" + base64.b64encode(client_proof),
            b"v=" + base64.b64encode(verifier))
