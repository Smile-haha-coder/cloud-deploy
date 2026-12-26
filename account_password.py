"""One-way authentication for CloudDeploy user accounts."""
import base64
import binascii
import hashlib
import hmac
import secrets


_ALGORITHM = 'pbkdf2_sha256'
_ROUNDS = 600_000


def _verifier(value):
    try:
        method, rounds, salt, digest = value.split('$')
        if method != _ALGORITHM or int(rounds) != _ROUNDS:
            return None
        salt = base64.b64decode(salt, validate=True)
        digest = base64.b64decode(digest, validate=True)
        return (salt, digest) if len(salt) == 16 and len(digest) == 32 else None
    except (AttributeError, ValueError, binascii.Error):
        return None


def hash_password(password):
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, _ROUNDS)
    return '$'.join((_ALGORITHM, str(_ROUNDS), base64.b64encode(salt).decode(),
                     base64.b64encode(digest).decode()))


def stored_password(value):
    """Keep an existing verifier or encode a legacy value once."""
    return hash_password(str(value)) if value and not _verifier(value) else value


def verify_password(password, stored, *, allow_legacy=False):
    if not password or not stored:
        return False
    parsed = _verifier(stored)
    if parsed is None:
        return (allow_legacy and not stored.startswith(_ALGORITHM + '$')
                and hmac.compare_digest(password.encode('utf-8'), stored.encode('utf-8')))
    salt, expected = parsed
    actual = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, _ROUNDS)
    return hmac.compare_digest(actual, expected)
