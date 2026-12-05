from datetime import datetime, timezone
import re
import secrets

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError
import jwt

from app.errors import ApiError


_HASHER = PasswordHasher(type=Type.ID, memory_cost=65536, time_cost=3, parallelism=4)
_DUMMY_HASH = _HASHER.hash(secrets.token_urlsafe(32))


def hash_password(password):
    return _HASHER.hash(password)


def verify_password(password, password_hash):
    target = password_hash or _DUMMY_HASH
    try:
        matched = _HASHER.verify(target, password)
    except InvalidHashError:
        # Invalid stored hashes have the same public failure as unknown accounts.
        verify_password(password, None)
        return False
    except VerificationError:
        return False
    return bool(password_hash and matched)


class Tokens:
    def __init__(self, settings):
        self.secret = settings.jwt_secret
        self.ttl = settings.token_ttl_seconds

    def issue(self, user_id):
        now = int(datetime.now(timezone.utc).timestamp())
        return jwt.encode({"sub": str(user_id), "iat": now, "exp": now + self.ttl},
                          self.secret, algorithm="HS256")

    def actor_id(self, token):
        try:
            claims = jwt.decode(token, self.secret, algorithms=["HS256"],
                                options={"require": ["sub", "iat", "exp"]})
            subject = claims["sub"]
            if (not isinstance(subject, str) or not re.fullmatch(r"[1-9][0-9]{0,18}", subject)
                    or int(subject) > 2**63 - 1
                    or type(claims["iat"]) is not int or type(claims["exp"]) is not int
                    or claims["exp"] <= claims["iat"]):
                raise jwt.InvalidTokenError()
            return int(subject)
        except jwt.InvalidTokenError:
            raise ApiError(401, "INVALID_TOKEN", headers={"WWW-Authenticate": "Bearer"}) from None
