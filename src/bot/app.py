from __future__ import annotations

import logging

from telegram import BotCommand as TgBotCommand
from telegram import Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from src.bot import handlers
from src.commands import COMMANDS
from src.config import settings
from src.scheduler import jobs as scheduler_jobs

logger = logging.getLogger(__name__)


async def _post_init(app: Application) -> None:
    await app.bot.set_my_commands(
        [TgBotCommand(cmd.name, cmd.description) for cmd in COMMANDS]
    )
    scheduler_jobs.set_application(app)


async def _on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.exception(
        "unhandled handler error: update=%r", update, exc_info=context.error
    )
    chat = None
    if isinstance(update, Update) and update.effective_chat is not None:
        chat = update.effective_chat
    if chat is not None:
        try:
            await chat.send_message(
                "⚠️ 내부 오류가 발생했어요. 잠시 후 다시 시도해주세요. "
                "(서버 로그에 자세한 내용이 기록됐습니다)"
            )
        except Exception:
            logger.exception("failed to notify user about error")


def build_application() -> Application:
    app: Application = (
        ApplicationBuilder()
        .token(settings.telegram_bot_token)
        .post_init(_post_init)
        .build()
    )
    app.add_error_handler(_on_error)

    app.add_handler(CommandHandler("start", handlers.cmd_start))
    app.add_handler(CommandHandler("help", handlers.cmd_help))
    app.add_handler(CommandHandler("disclaimer", handlers.cmd_disclaimer))
    app.add_handler(CommandHandler("settime", handlers.cmd_settime))
    app.add_handler(CommandHandler("list", handlers.cmd_list))
    app.add_handler(CommandHandler("today", handlers.cmd_today))
    app.add_handler(CommandHandler("history", handlers.cmd_history))
    app.add_handler(CommandHandler("history_year", handlers.cmd_history_year))
    app.add_handler(CommandHandler("cancel", handlers.cmd_cancel))
    app.add_handler(CommandHandler("report", handlers.cmd_report))
    app.add_handler(CommandHandler("sideeffect", handlers.cmd_sideeffect))
    app.add_handler(CommandHandler("supplement", handlers.cmd_supplement))

    app.add_handler(MessageHandler(filters.PHOTO, handlers.on_photo))
    app.add_handler(CallbackQueryHandler(handlers.on_callback))

    return app
