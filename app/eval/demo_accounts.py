"""Ready-made logins for people reviewing a deployment (documented in the README).

Created at startup when SEED_DEMO_ACCOUNTS=true. The password is public on purpose, so never enable this on
a deployment that holds real customer data.
"""

from __future__ import annotations

import logging

from app import db
from app.common import new_id
from app.config import settings
from app.eval.router import DEFAULT_MENU
from app.security import hash_password

log = logging.getLogger("tomato.demo")

DEMO_PASSWORD = "tomato-demo-123"
# (role, email, name, lat, lng). In Pune on purpose: demo cities and load tests fill Bengaluru, Mumbai, Delhi and Hyderabad
# with test restaurants and riders, and these four should always find each other.
DEMO_ACCOUNTS = (
    ("customer", "customer@demo.tomato", "Demo Customer", 18.5289, 73.8925),
    ("restaurant", "restaurant@demo.tomato", "Demo Kitchen", 18.5362, 73.8940),
    ("rider", "rider@demo.tomato", "Demo Rider", 18.5390, 73.8895),
    ("admin", "admin@demo.tomato", "Demo Admin", None, None),
)


async def seed_demo_accounts() -> None:
    """Idempotent: accounts that already exist are left alone, so restarts never reset their orders or menu."""
    if not settings.seed_demo_accounts:
        return
    async with db.pool().acquire() as conn, conn.transaction():
        for role, email, name, lat, lng in DEMO_ACCOUNTS:
            user_id = await conn.fetchval(
                "INSERT INTO users (id, role, name, email, password_hash, lat, lng, menu) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7, $8) ON CONFLICT (email) DO NOTHING RETURNING id",
                new_id(),
                role,
                name,
                email,
                hash_password(DEMO_PASSWORD),
                lat,
                lng,
                DEFAULT_MENU if role == "restaurant" else None,
            )
            if user_id and role == "rider":
                await conn.execute("INSERT INTO riders (id, capacity) VALUES ($1, $2)", user_id, settings.default_rider_capacity)
    log.info("demo accounts are available (SEED_DEMO_ACCOUNTS=true)")
