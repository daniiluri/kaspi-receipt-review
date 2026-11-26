from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage, SimpleEventIsolation
from yaml import YAMLError

from bot.config import DEFAULT_CONFIG_PATH, ContentManager, Settings
from bot.db import Database
from bot.handlers.admin import build_admin_router
from bot.handlers.user import build_user_router
from bot.services.kaspi_ocr import check_ocr_dependencies

logger = logging.getLogger(__name__)


def build_dispatcher(
    settings: Settings,
    content_manager: ContentManager,
    db: Database,
) -> Dispatcher:
    dp = Dispatcher(
        storage=MemoryStorage(),
        events_isolation=SimpleEventIsolation(),
        settings=settings,
        content_manager=content_manager,
        db=db,
    )
    dp.include_routers(build_admin_router(), build_user_router())
    return dp


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
    )
    settings = Settings.from_env()
    content_manager = ContentManager(settings.config_path)
    check_ocr_dependencies()
    db = Database(settings.db_path)
    dp = build_dispatcher(settings, content_manager, db)
    async with Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    ) as bot:
        await db.connect()
        try:
            if settings.admin_username and not settings.admin_ids:
                admin_id = await db.resolve_admin(settings.admin_username)
                if admin_id is not None:
                    settings.admin_ids = frozenset({admin_id})
            if not settings.preview_mode and not settings.admin_ids:
                raise ValueError("Link an admin account in preview mode before accepting requests.")
            interrupted = await db.recover_interrupted_reviews()
            if interrupted:
                logger.warning("%d older requests need reconciliation in /pending", interrupted)
            logger.info(
                "Starting Kaspi receipt review (%d admin chats, preview_mode=%s)",
                len(settings.admin_ids),
                settings.preview_mode,
            )
            await bot.delete_webhook(drop_pending_updates=False)
            await dp.start_polling(bot, close_bot_session=False)
        finally:
            await db.close()


def cli() -> None:
    parser = argparse.ArgumentParser(description="Run Kaspi receipt review or validate its settings.")
    parser.add_argument(
        "--check-config",
        nargs="?",
        const=DEFAULT_CONFIG_PATH,
        type=Path,
        metavar="PATH",
        help="validate settings without starting the bot (default path: config/content.yaml)",
    )
    args = parser.parse_args()
    if args.check_config is None:
        asyncio.run(main())
        return

    try:
        ContentManager(args.check_config)
    except (OSError, ValueError, YAMLError) as exc:
        parser.error(f"Configuration check failed. {exc}")
    print(f"{args.check_config} is valid.")


if __name__ == "__main__":
    cli()
