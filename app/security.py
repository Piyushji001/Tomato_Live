"""Authentication (JWT) and role-based authorization.

Tokens are stateless HS256 JWTs carrying the user id (`sub`) and `role`.
Route handlers declare who may call them with `Depends(require_roles(...))`.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
from collections.abc import Callable
from dataclasses import dataclass

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.common import is_uuid
from app.config import settings
from app.errors import AppError, forbidden, unauthorized

ROLES = ("customer", "restaurant", "rider", "admin")
JWT_ALGORITHM = "HS256"
JWT_ISSUER = "tomato-live"


@dataclass(frozen=True)
class Principal:
    id: str
    role: str

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"


# --- passwords (stdlib scrypt, no extra dependency) ---------------------------


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return "scrypt$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def verify_password(password: str, stored: str | None) -> bool:
    if not stored or not stored.startswith("scrypt$"):
        return False
    try:
        _, salt_b64, digest_b64 = stored.split("$")
        salt = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
    except ValueError:
        return False
    actual = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1, dklen=len(expected))
    return hmac.compare_digest(actual, expected)


# --- tokens ------------------------------------------------------------------


def create_token(user_id: str, role: str, ttl_seconds: int | None = None) -> str:
    if role not in ROLES:
        raise ValueError(f"unknown role {role}")
    now = int(time.time())
    claims = {
        "sub": str(user_id),
        "role": role,
        "iat": now,
        "exp": now + (ttl_seconds or settings.jwt_ttl_seconds),
        "iss": JWT_ISSUER,
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm=JWT_ALGORITHM)


def decode_token(token: str) -> Principal:
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            options={"require": ["sub", "role", "exp"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise unauthorized("Token has expired", code="TOKEN_EXPIRED") from exc
    except jwt.PyJWTError as exc:
        raise unauthorized("Invalid token", code="INVALID_TOKEN") from exc
    role = claims.get("role")
    if role not in ROLES:
        raise unauthorized("Invalid token role", code="INVALID_TOKEN")
    if not is_uuid(str(claims["sub"])):  # every user id is a UUID; anything else never reaches SQL
        raise unauthorized("Invalid token subject", code="INVALID_TOKEN")
    return Principal(id=str(claims["sub"]), role=role)


def peek_subject(request: Request) -> str | None:
    """Best-effort 'who is this' for rate limiting. Never raises."""
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        try:
            return decode_token(auth[7:].strip()).id
        except AppError:
            return None
    return None


# --- FastAPI dependencies --------------------------------------------------------

_bearer = HTTPBearer(auto_error=False, description="JWT from /api/auth/login, /api/auth/register or /api/eval/actors")


async def get_principal(creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Principal:
    if creds is None or not creds.credentials:
        raise unauthorized()
    return decode_token(creds.credentials)


async def get_principal_sse(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Principal:
    """Like get_principal, but also accepts ?token=... because browser EventSource cannot set headers."""
    if creds is not None and creds.credentials:
        return decode_token(creds.credentials)
    token = request.query_params.get("token") or request.query_params.get("access_token")
    if not token:
        raise unauthorized()
    return decode_token(token)


def require_roles(*roles: str) -> Callable[..., Principal]:
    """Dependency factory: `principal: Principal = Depends(require_roles("customer", "admin"))`."""
    unknown = set(roles) - set(ROLES)
    if unknown:
        raise ValueError(f"unknown roles {unknown}")

    async def _dependency(principal: Principal = Depends(get_principal)) -> Principal:
        if principal.role not in roles:
            raise forbidden(
                f"This endpoint requires role: {', '.join(roles)}",
                code="FORBIDDEN_ROLE",
                details={"your_role": principal.role, "allowed_roles": list(roles)},
            )
        return principal

    return _dependency


def ensure_self_or_admin(principal: Principal, user_id: str) -> None:
    """Riders may only act on their own /api/riders/{id}/... resources."""
    if principal.is_admin:
        return
    if principal.id != str(user_id):
        raise forbidden("You can only act on your own account", code="NOT_YOUR_RESOURCE")
