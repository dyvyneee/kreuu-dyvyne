"""Registration, sign-in and tokens for the web dashboard.

Passwords are hashed with scrypt (Python standard library, memory-hard).
Tokens are short JWTs signed with KREUU_JWT_SECRET.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import time

import jwt  # PyJWT

from app.core.store.sql import SQLStore

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_N, _R, _P = 2**14, 8, 1


class AuthError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str) -> bool:
    try:
        _, salt_b64, digest_b64 = stored.split("$")
        salt, expected = base64.b64decode(salt_b64), base64.b64decode(digest_b64)
    except ValueError:
        return False
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=len(expected))
    return hmac.compare_digest(digest, expected)


def validate_registration(email: str, password: str) -> None:
    if not EMAIL_RE.match(email or ""):
        raise AuthError("Enter a valid email address.")
    if len(password or "") < 8:
        raise AuthError("Use a password of at least 8 characters.")
    if password.lower() == password and not re.search(r"\d", password):
        raise AuthError("Add a number or a capital letter to your password.")


class AuthService:
    def __init__(self, store: SQLStore, secret: str, ttl_minutes: int = 60 * 24 * 7, notifier=None):
        if secret in ("", "change-me") and os.environ.get("KREUU_ENV") == "production":
            raise RuntimeError("Set KREUU_JWT_SECRET before running in production.")
        if secret in ("", "change-me"):
            import logging, secrets
            logging.getLogger("kreuu.auth").warning(
                "KREUU_JWT_SECRET not set: using a temporary secret (sign-ins reset on restart).")
            secret = secrets.token_urlsafe(48)
        self.store, self.secret, self.ttl, self.notifier = store, secret, ttl_minutes, notifier

    def register(self, email: str, password: str, name: str = "") -> dict:
        validate_registration(email, password)
        if self.store.user_by_email(email):
            raise AuthError("An account with this email already exists. Sign in instead.", 409)
        uid = self.store.create_user(email, name.strip()[:80], hash_password(password))
        if self.notifier:
            self.notifier.event("user", {"email": email.lower(), "name": name.strip()[:80]})
        return self._session(uid)

    def login(self, email: str, password: str) -> dict:
        user = self.store.user_by_email(email or "")
        if not user or not verify_password(password or "", user["password_hash"]):
            raise AuthError("Email or password is incorrect.", 401)
        return self._session(user["id"])

    def user_from_token(self, token: str) -> dict:
        try:
            data = jwt.decode(token, self.secret, algorithms=["HS256"])
        except jwt.ExpiredSignatureError as exc:
            raise AuthError("Your session has expired. Sign in again.", 401) from exc
        except jwt.InvalidTokenError as exc:
            raise AuthError("Sign in to continue.", 401) from exc
        user = self.store.user_by_id(data.get("sub", ""))
        if not user:
            raise AuthError("Sign in to continue.", 401)
        return user

    def _session(self, uid: str) -> dict:
        exp = int(time.time()) + self.ttl * 60
        token = jwt.encode({"sub": uid, "exp": exp}, self.secret, algorithm="HS256")
        user = self.store.user_by_id(uid)
        return {"access_token": token, "token_type": "bearer", "expires_at": exp, "user": public_user(user)}


def public_user(user: dict | None) -> dict:
    if not user:
        return {}
    return {"id": user["id"], "email": user["email"], "name": user["name"],
            "preferences": user.get("preferences", {})}
