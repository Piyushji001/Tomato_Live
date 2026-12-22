"""Standalone dispatch worker: `python -m app.worker`.

Use this to scale dispatch separately from the API (set RUN_WORKER=false on the
API instances). Any number of these can run at once.
"""

from __future__ import annotations

import asyncio
import logging
import signal

from app import db, redis_client
from app.config import settings
from app.dispatch.queue import ensure_group
from app.dispatch.worker import DispatchWorker

log = logging.getLogger("tomato.worker")


async def main() -> None:
    logging.basicConfig(level=settings.log_level.upper(), format="%(asctime)s %(levelname)s %(name)s %(message)s")
    pool = await db.connect(settings.database_url, settings.db_pool_min, settings.db_pool_max)
    await db.run_migrations(pool)
    await redis_client.connect(settings.redis_url)
    await ensure_group()

    worker = DispatchWorker()
    await worker.start()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    log.info("standalone dispatch worker running; Ctrl+C to stop")
    try:
        await stop.wait()
    finally:
        await worker.stop()
        await redis_client.close()
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
