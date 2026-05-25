from __future__ import annotations

import asyncio
import logging
import signal
from logging.handlers import RotatingFileHandler
from pathlib import Path

from src.bot.app import build_application
from src.config import settings
from src.db.session import init_db
from src.ocr.paddle_ocr import PaddleOcrEngine
from src.scheduler import jobs as scheduler_jobs
from src.scheduler.registry import get_scheduler, shutdown


def _configure_logging() -> None:
    log_dir = Path("./data")
    log_dir.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    root = logging.getLogger()
    root.setLevel(settings.log_level)
    # Wipe any default handlers (basicConfig double-registration on reload)
    for h in list(root.handlers):
        root.removeHandler(h)

    stream = logging.StreamHandler()
    stream.setFormatter(fmt)
    root.addHandler(stream)

    file_handler = RotatingFileHandler(
        log_dir / "bot.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)


async def run() -> None:
    _configure_logging()
    logger = logging.getLogger(__name__)
    logger.info("initializing database...")
    await init_db()

    logger.info("pre-warming PaddleOCR (one-time model load)...")
    try:
        await asyncio.wait_for(
            asyncio.to_thread(PaddleOcrEngine.instance), timeout=180
        )
        logger.info("PaddleOCR ready")
    except asyncio.TimeoutError:
        logger.error("PaddleOCR pre-warm timed out after 180s — bot will continue but first photo may fail")
    except Exception:
        logger.exception("PaddleOCR pre-warm failed")

    logger.info("building telegram application...")
    app = build_application()

    await app.initialize()
    scheduler_jobs.set_application(app)

    logger.info("starting scheduler...")
    scheduler = get_scheduler()
    scheduler.start()

    await scheduler_jobs.rehydrate_from_db()

    await app.start()
    if app.updater is not None:
        await app.updater.start_polling(drop_pending_updates=False)

    logger.info("bot running. press Ctrl+C to stop.")
    stop_event = asyncio.Event()

    def _handle_signal(*_args: object) -> None:
        stop_event.set()

    loop = asyncio.get_running_loop()
    try:
        loop.add_signal_handler(signal.SIGINT, _handle_signal)
        loop.add_signal_handler(signal.SIGTERM, _handle_signal)
    except NotImplementedError:
        pass

    try:
        await stop_event.wait()
    except KeyboardInterrupt:
        pass
    finally:
        logger.info("shutting down...")
        if app.updater is not None and app.updater.running:
            await app.updater.stop()
        if app.running:
            await app.stop()
        await app.shutdown()
        await shutdown()


def main() -> None:
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
