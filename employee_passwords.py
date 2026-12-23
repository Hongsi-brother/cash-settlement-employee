"""Password verification and bounded, per-link attempt limits."""
from collections import OrderedDict
import hashlib
import hmac
import secrets
from threading import Lock
from time import monotonic

PASSWORD_FIELD = '직원조회 비밀번호 해시'
_lock = Lock()
_attempts = OrderedDict()


def _derive(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=1,
                          maxmem=64 * 1024 * 1024, dklen=32)


def hash_password(password):
    if not 8 <= len(password) <= 128:
        raise ValueError('비밀번호는 8~128자로 입력하세요.')
    salt = secrets.token_bytes(16)
    return f'scrypt1:{salt.hex()}:{_derive(password, salt).hex()}'


def verify_password(password, stored):
    try:
        version, salt, digest = stored.split(':')
        if version != 'scrypt1' or len(salt) != 32 or len(digest) != 64 or not 8 <= len(password) <= 128:
            return False
        return hmac.compare_digest(_derive(password, bytes.fromhex(salt)), bytes.fromhex(digest))
    except ValueError:
        return False


def authenticate_password(key, password, stored):
    now = monotonic()
    with _lock:
        blocked_until, failures = _attempts.get(key, (0, 0))
        if blocked_until > now:
            return False, True
        # Reserve the attempt before computing the hash so parallel sessions share the delay.
        if now - blocked_until > 600:
            failures = 0
        _attempts[key] = (now + min(2 ** min(failures, 6), 60), failures + 1)
        _attempts.move_to_end(key)
        if len(_attempts) > 4096:
            _attempts.popitem(last=False)
    valid = verify_password(password, stored)
    if valid:
        with _lock:
            _attempts.pop(key, None)
    return valid, False
