import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from bot.handlers import admin, menu, orders, start
from config.settings import settings

logger = logging.getLogger(__name__)


async def _log_update_middleware(handler, event, data):
    user = None
    text = None
    if getattr(event, "message", None):
        user = event.message.from_user
        text = f"MESSAGE: {event.message.text!r}"
    elif getattr(event, "callback_query", None):
        user = event.callback_query.from_user
        text = f"CALLBACK: {event.callback_query.data!r}"
    user_info = f"{user.id} (@{user.username})" if user else "Anon"
    state = data.get("state")
    current_state = await state.get_state() if state else None
    logger.info(">>> TELEGRAM EVENT #%s from %s (FSM State: %s) -> %s", getattr(event, "update_id", "?"), user_info, current_state, text)
    return await handler(event, data)


def create_bot() -> tuple[Bot, Dispatcher]:
    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    dp.update.outer_middleware(_log_update_middleware)
    dp.include_router(admin.router)
    dp.include_router(start.router)
    dp.include_router(menu.router)
    dp.include_router(orders.router)
    return bot, dp


async def run_bot() -> None:
    bot, dp = create_bot()
    logger.info("Bot starting polling...")
    await dp.start_polling(bot)
