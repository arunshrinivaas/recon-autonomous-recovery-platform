"""Dedicated RECON background worker entrypoint (python -m backend.app.worker)."""

import asyncio
import logging
import signal

from backend.app import database
from backend.app.config import settings
from backend.app.database import Base
from backend.app.services.worker_lifecycle import background_manager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("recon.worker.main")


async def run_worker() -> None:
    if settings.environment != "PRODUCTION":
        Base.metadata.create_all(bind=database.engine)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    started = await background_manager.start(role="worker")
    if not started:
        logger.warning("Worker process did not acquire background lock; exiting.")
        return

    logger.info("RECON dedicated worker running (event_bus_mode=%s).", settings.event_bus_mode)
    try:
        await stop_event.wait()
    finally:
        await background_manager.stop()
        database.engine.dispose()
        logger.info("RECON dedicated worker shut down cleanly.")


if __name__ == "__main__":
    asyncio.run(run_worker())
