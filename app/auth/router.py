"""Auth endpoints: register, login, me. Admins are bootstrapped from env (ADMIN_EMAIL / ADMIN_PASSWORD)."""

from __future__ import annotations

import logging
from typing import Any, Literal

import asyncpg
from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, model_validator

from app import db
from app.common import iso, new_id
from app.config import settings
from app.errors import conflict, error_responses, not_found, unauthorized
from app.ratelimit import rate_limit
from app.security import Principal, create_token, get_principal, hash_password, verify_password

log = logging.getLogger("tomato.auth")

router = APIRouter(prefix="/api/auth", tags=["auth"], dependencies=[rate_limit("auth", settings.auth_rate_limit_per_minute)])

EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class RegisterIn(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "role": "customer",
                "name": "Asha",
                "email": "asha@example.com",
                "password": "s3cret-pass",
                "lat": 12.9716,
                "lng": 77.5946,
            }
        }
    )

    role: Literal["customer", "restaurant", "rider"]
    name: str = Field(min_length=1, max_length=120)
    email: str = Field(pattern=EMAIL_PATTERN, max_length=254)
    password: str = Field(min_length=8, max_length=128)
    phone: str | None = Field(default=None, max_length=32)
    lat: float | None = Field(default=None, ge=-90, le=90, description="Restaurant location / customer default drop-off")
    lng: float | None = Field(default=None, ge=-180, le=180)
    capacity: int | None = Field(default=None, ge=1, le=10, description="Riders only: max concurrent orders")

    @model_validator(mode="after")
    def _check(self) -> RegisterIn:
        if (self.lat is None) != (self.lng is None):
            raise ValueError("lat and lng must be provided together")
        if self.role == "restaurant" and self.lat is None:
            raise ValueError("restaurants must provide lat/lng")
        return self


class LoginIn(BaseModel):
    email: str = Field(pattern=EMAIL_PATTERN, max_length=254)
    password: str = Field(min_length=1, max_length=128)


class UserOut(BaseModel):
    id: str
    role: str
    name: str
    email: str | None = None
    lat: float | None = None
    lng: float | None = None
    capacity: int | None = None
    created_at: str | None = None


class AuthOut(BaseModel):
    token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut


def _user_out(row: Any, capacity: int | None = None) -> UserOut:
    return UserOut(
        id=str(row["id"]),
        role=row["role"],
        name=row["name"],
        email=row["email"],
        lat=row["lat"],
        lng=row["lng"],
        capacity=capacity,
        created_at=iso(row["created_at"]),
    )


@router.post("/register", response_model=AuthOut, status_code=201, responses=error_responses(409, 422, 429))
async def register(body: RegisterIn) -> AuthOut:
    user_id = new_id()
    try:
        async with db.pool().acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                "INSERT INTO users (id, role, name, email, password_hash, phone, lat, lng) "
                "VALUES ($1, $2, $3, lower($4), $5, $6, $7, $8) RETURNING *",
                user_id,
                body.role,
                body.name,
                body.email,
                hash_password(body.password),
                body.phone,
                body.lat,
                body.lng,
            )
            capacity = None
            if body.role == "rider":
                capacity = body.capacity or settings.default_rider_capacity
                await conn.execute("INSERT INTO riders (id, capacity) VALUES ($1, $2)", user_id, capacity)
    except asyncpg.UniqueViolationError as exc:
        raise conflict("EMAIL_TAKEN", "An account with this email already exists") from exc
    return AuthOut(token=create_token(user_id, body.role), expires_in=settings.jwt_ttl_seconds, user=_user_out(row, capacity))


@router.post("/login", response_model=AuthOut, responses=error_responses(401, 422, 429))
async def login(body: LoginIn) -> AuthOut:
    row = await db.pool().fetchrow("SELECT * FROM users WHERE email = lower($1)", body.email)
    if row is None or not verify_password(body.password, row["password_hash"]):
        raise unauthorized("Invalid email or password", code="INVALID_CREDENTIALS")
    capacity = await db.pool().fetchval("SELECT capacity FROM riders WHERE id = $1", row["id"]) if row["role"] == "rider" else None
    return AuthOut(token=create_token(str(row["id"]), row["role"]), expires_in=settings.jwt_ttl_seconds, user=_user_out(row, capacity))


@router.get("/me", response_model=UserOut, responses=error_responses(401, 404))
async def me(principal: Principal = Depends(get_principal)) -> UserOut:
    row = await db.pool().fetchrow("SELECT * FROM users WHERE id = $1", principal.id)
    if row is None:
        raise not_found("user")
    capacity = await db.pool().fetchval("SELECT capacity FROM riders WHERE id = $1", row["id"]) if row["role"] == "rider" else None
    return _user_out(row, capacity)


async def bootstrap_admin() -> None:
    """Create/refresh the admin account from env so ops endpoints are usable on a fresh deploy."""
    if not settings.admin_email or not settings.admin_password:
        return
    async with db.pool().acquire() as conn:
        existing = await conn.fetchrow("SELECT id FROM users WHERE email = lower($1)", settings.admin_email)
        if existing is None:
            await conn.execute(
                "INSERT INTO users (id, role, name, email, password_hash) VALUES ($1, 'admin', 'Admin', lower($2), $3)",
                new_id(),
                settings.admin_email,
                hash_password(settings.admin_password),
            )
            log.info("bootstrapped admin user %s", settings.admin_email)
        else:
            await conn.execute(
                "UPDATE users SET role = 'admin', password_hash = $2 WHERE id = $1",
                existing["id"],
                hash_password(settings.admin_password),
            )
