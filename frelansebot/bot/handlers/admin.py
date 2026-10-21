import asyncio
import logging
from pathlib import Path
from typing import Any

from aiogram import F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message
from pypdf import PdfReader

from bot.keyboards.main import BTN_AI, ai_control_keyboard, profile_keyboard, site_filters_keyboard
from config.settings import settings
from database.engine import async_session
from database.repository import Repository
from services.excel_logger import excel_logger
from services.llm_client import llm_client
from services.memory_manager import memory_manager
from services.robo_applicant import robo_applicant
from services.system_keeper import system_keeper

logger = logging.getLogger(__name__)

router = Router()


class AdminStates(StatesGroup):
    waiting_for_resume = State()
    waiting_for_github = State()
    waiting_for_contacts = State()


def _is_admin(user_id: int) -> bool:
    return user_id in settings.admin_id_list


async def _render_dashboard_text() -> str:
    audit_stats = await excel_logger.get_stats()
    source_label = memory_manager.get_source_mode_label()
    min_score = memory_manager.get_min_match_score()
    resume_status = "✅ Загружено (файл data/resume.pdf)" if memory_manager.has_resume() else "❌ Не загружено"
    profile = memory_manager.get_profile_facts()
    answers_count = len(profile.get("form_answers", {}))

    return (
        "🤖 <b>Пульт управления ИИ-Ассистентом (Qwen 2.5)</b>\n\n"
        f"👤 <b>Кандидат:</b> {profile.get('name', 'Artem')} ({profile.get('title', 'Senior Backend')})\n"
        f"📄 <b>Резюме для откликов:</b> {resume_status}\n"
        f"🎯 <b>Порог прохода с сайтов:</b> <b>{min_score}%</b>\n"
        f"🌐 <b>Режим источников:</b> {source_label}\n"
        f"🧠 <b>Сохранённых ответов для форм:</b> {answers_count}\n\n"
        f"📊 <b>Статистика аудита:</b>\n"
        f"  • Всего оценено: <b>{audit_stats.get('total', 0)}</b>\n"
        f"  • ✅ Одобрено (≥50%): <b>{audit_stats.get('approved', 0)}</b>\n"
        f"  • ❌ Отклонено (&lt;50%): <b>{audit_stats.get('rejected', 0)}</b>\n\n"
        "<i>Выбери действие кнопками ниже:</i>"
    )


def _render_site_filters_text() -> str:
    from collector.web_scraper import web_job_scraper
    min_score = memory_manager.get_min_match_score()
    min_salary = memory_manager.get_min_salary()
    source_label = memory_manager.get_source_mode_label()
    seen_cnt = web_job_scraper.seen_count
    poll_min = memory_manager.get_site_poll_interval() // 60

    return (
        "🎯 <b>Настройки фильтрации вакансий с сайтов (Qwen 2.5)</b>\n\n"
        f"📊 <b>Порог прохождения (Match Score):</b> <b>{min_score}%</b>\n"
        "<i>Вакансии с оценкой ниже этого порога отсекаются и не присылаются в Telegram (но сохраняются в Excel-аудит).</i>\n\n"
        f"💰 <b>Минимальная зарплата:</b> <b>${min_salary}</b> / мес.\n"
        f"🌐 <b>Текущий источник:</b> <b>{source_label}</b>\n"
        f"⏱ <b>Авто-проверка сайтов:</b> <b>каждые {poll_min} мин.</b>\n"
        f"📦 <b>В истории просмотренных:</b> <b>{seen_cnt} ссылок</b>\n\n"
        "<i>Нажмите кнопку ниже, чтобы изменить порог прохода, зарплату или запустить поиск:</i>"
    )


@router.callback_query(F.data == "ai:site_filters")
async def cb_site_filters(callback: CallbackQuery) -> None:
    """Экран настройки фильтров вакансий с сайтов."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    text = _render_site_filters_text()
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=site_filters_keyboard())


@router.callback_query(F.data.startswith("ai:set_score:"))
async def cb_set_match_score(callback: CallbackQuery) -> None:
    """Изменение порога совпадения (Match Score) вакансий с сайтов."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    score = int(callback.data.split(":")[2])
    memory_manager.set_min_match_score(score)
    await callback.answer(f"Порог изменён на {score}%! Вакансии от {score}% будут приходить в чат.", show_alert=False)
    text = _render_site_filters_text()
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=site_filters_keyboard())


@router.callback_query(F.data.startswith("ai:set_salary:"))
async def cb_set_min_salary(callback: CallbackQuery) -> None:
    """Изменение минимальной зарплаты."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    salary = int(callback.data.split(":")[2])
    memory_manager.set_min_salary(salary)
    await callback.answer(f"Минимальная зарплата установлена на ${salary}!", show_alert=False)
    text = _render_site_filters_text()
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=site_filters_keyboard())


@router.callback_query(F.data == "ai:flt_toggle_source")
async def cb_flt_toggle_source(callback: CallbackQuery) -> None:
    """Переключение источника из меню фильтров."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    mode, label = memory_manager.toggle_source_mode()
    await callback.answer(f"Режим переключен: {label}", show_alert=False)
    text = _render_site_filters_text()
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=site_filters_keyboard())


@router.callback_query(F.data == "ai:reset_seen_urls")
async def cb_reset_seen_urls(callback: CallbackQuery) -> None:
    """Сброс истории просмотренных ссылок для повторной оценки."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    from collector.web_scraper import web_job_scraper
    count = web_job_scraper.clear_seen_urls()
    await callback.answer(f"История очищена ({count} ссылок)! Все вакансии на сайтах будут переоценены заново с текущим порогом.", show_alert=True)
    text = _render_site_filters_text()
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=site_filters_keyboard())


@router.callback_query(F.data == "ai:scrape_now")
async def cb_scrape_now(callback: CallbackQuery) -> None:
    """Принудительный внеочередной запуск сканирования сайтов."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    from collector.web_scraper import web_job_scraper
    await callback.answer("🚀 Запущено сканирование сайтов! Qwen начинает сбор и оценку вакансий...", show_alert=True)
    asyncio.create_task(web_job_scraper.run_once())


def _matches_ai_panel(text: str | None) -> bool:
    if not text:
        return False
    t = text.lower().strip()
    return (
        t == BTN_AI.lower()
        or "пульт" in t
        or "qwen" in t
        or "квен" in t
    )


@router.message(Command("ai"), StateFilter("*"))
@router.message(Command("control"), StateFilter("*"))
@router.message(Command("qwen"), StateFilter("*"))
@router.message(F.text.func(_matches_ai_panel), StateFilter("*"))
async def cmd_ai_dashboard(message: Message, state: FSMContext) -> None:
    """Открывает интерактивный пульт управления Qwen."""
    await state.clear()
    logger.info("Opening AI dashboard for user %s (%s)", message.from_user.id, message.from_user.username)
    if not _is_admin(message.from_user.id):
        logger.warning("User %s is not in admin_id_list %s", message.from_user.id, settings.admin_id_list)
        await message.answer(
            f"⛔ <b>Доступ к пульту Qwen ограничен.</b>\n\n"
            f"Твой Telegram ID: <code>{message.from_user.id}</code>\n"
            f"Разрешенные админы в .env: <code>{settings.admin_id_list}</code>\n\n"
            f"Чтобы открыть пульт управления, добавь этот ID в файл <code>.env</code> в строку <code>ADMIN_IDS=</code> и перезапусти бота.",
            parse_mode="HTML",
        )
        return

    text = await _render_dashboard_text()
    await message.answer(text, parse_mode="HTML", reply_markup=ai_control_keyboard())


@router.callback_query(F.data == "ai:panel", StateFilter("*"))
async def cb_ai_dashboard(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    if not _is_admin(callback.from_user.id):
        await callback.answer(f"⛔ Твой ID: {callback.from_user.id} не в ADMIN_IDS в .env", show_alert=True)
        return

    text = await _render_dashboard_text()
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=ai_control_keyboard())


@router.callback_query(F.data == "ai:profile")
async def cb_profile(callback: CallbackQuery) -> None:
    """Просмотр данных профиля."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    text = memory_manager.get_formatted_profile()
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=profile_keyboard())


@router.callback_query(F.data == "ai:upload_resume")
async def cb_upload_resume(callback: CallbackQuery, state: FSMContext) -> None:
    """Запрос на загрузку файла резюме."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    await state.set_state(AdminStates.waiting_for_resume)
    cancel_kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="❌ Отмена", callback_data="ai:panel")]]
    )
    await callback.message.answer(
        "📄 <b>Загрузка резюме для Qwen</b>\n\n"
        "Отправь мне файл резюме (документ <b>PDF</b> или <b>DOCX</b>) "
        "либо просто пришли полный текст резюме прямо в чат сообщением.\n\n"
        "<i>Qwen автоматически прочитает его, выделит ключевой стек, проекты, опыт "
        "и сохранит файл, чтобы прикреплять его при авто-откликах через Робо-руку!</i>",
        parse_mode="HTML",
        reply_markup=cancel_kb,
    )
    await callback.answer()


@router.message(AdminStates.waiting_for_resume, F.document)
async def handle_resume_document(message: Message, state: FSMContext) -> None:
    """Обработка документа резюме (PDF/DOCX/TXT)."""
    if not _is_admin(message.from_user.id):
        return

    doc = message.document
    file_name = doc.file_name or "resume.pdf"
    wait_msg = await message.answer("⏳ <i>Скачиваю и анализирую резюме через Qwen 2.5...</i>", parse_mode="HTML")

    try:
        resume_dir = memory_manager.file_path.parent
        resume_dir.mkdir(parents=True, exist_ok=True)
        save_path = resume_dir / "resume.pdf"

        # Скачиваем файл из Telegram
        await message.bot.download(doc, destination=save_path)

        # Извлекаем текст
        extracted_text = ""
        if file_name.lower().endswith(".pdf"):
            try:
                reader = PdfReader(str(save_path))
                extracted_text = "\n".join(page.extract_text() or "" for page in reader.pages)
            except Exception as e:
                logger.error("Failed to parse PDF text: %s", e)

        if not extracted_text.strip():
            extracted_text = f"Резюме кандидата: {file_name}"

        # Запускаем анализ через Qwen
        parsed_data = await llm_client.parse_resume(extracted_text)

        # Обновляем профиль соискателя
        updates: dict[str, Any] = {
            "resume_file": str(save_path.name),
            "resume_text": extracted_text[:3000],
        }
        if parsed_data.get("name"):
            updates["name"] = parsed_data["name"]
        if parsed_data.get("title"):
            updates["title"] = parsed_data["title"]
        if parsed_data.get("github"):
            updates["github"] = parsed_data["github"]
        if parsed_data.get("linkedin"):
            updates["linkedin"] = parsed_data["linkedin"]

        contacts = memory_manager.get_profile_facts().get("contacts", {})
        if parsed_data.get("email"):
            contacts["email"] = parsed_data["email"]
        if parsed_data.get("phone"):
            contacts["phone"] = parsed_data["phone"]
        if parsed_data.get("telegram"):
            contacts["telegram"] = parsed_data["telegram"]
        updates["contacts"] = contacts

        memory_manager.update_profile_facts(updates)

        # Если Qwen нашла новые технологии — добавим в память
        for tech in parsed_data.get("technologies", []):
            clean_tech = tech.split("(")[0].strip()
            memory_manager.add_technology(clean_tech)

        await state.clear()
        await wait_msg.edit_text(
            f"✅ <b>Резюме успешно загружено и проанализировано Qwen!</b>\n\n"
            f"👤 <b>Кандидат:</b> {updates.get('name', 'Artem')}\n"
            f"💼 <b>Позиция:</b> {updates.get('title', 'Backend Developer')}\n"
            f"💡 <b>Выжимка:</b>\n<i>{parsed_data.get('summary', 'Опыт сохранен в память')}</i>\n\n"
            f"📁 <i>Файл сохранён в {save_path.name} и будет использоваться Робо-рукой!</i>",
            parse_mode="HTML",
            reply_markup=ai_control_keyboard(),
        )

    except Exception as e:
        logger.exception("Failed to process resume: %s", e)
        await wait_msg.edit_text(f"❌ Ошибка обработки резюме: {e}")


@router.message(AdminStates.waiting_for_resume, F.text)
async def handle_resume_text(message: Message, state: FSMContext) -> None:
    """Обработка резюме в виде текста."""
    if not _is_admin(message.from_user.id):
        return

    if message.text.startswith("/"):
        await state.clear()
        return

    wait_msg = await message.answer("⏳ <i>Анализирую текст резюме через Qwen...</i>", parse_mode="HTML")
    try:
        parsed_data = await llm_client.parse_resume(message.text)

        updates: dict[str, Any] = {
            "resume_text": message.text[:4000],
        }
        if parsed_data.get("name"):
            updates["name"] = parsed_data["name"]
        if parsed_data.get("title"):
            updates["title"] = parsed_data["title"]
        if parsed_data.get("github"):
            updates["github"] = parsed_data["github"]
        if parsed_data.get("linkedin"):
            updates["linkedin"] = parsed_data["linkedin"]

        memory_manager.update_profile_facts(updates)
        await state.clear()

        await wait_msg.edit_text(
            f"✅ <b>Текст резюме сохранён и проанализирован!</b>\n\n"
            f"👤 <b>Имя:</b> {updates.get('name')}\n"
            f"💼 <b>Позиция:</b> {updates.get('title')}\n\n"
            f"<i>{parsed_data.get('summary')}</i>",
            parse_mode="HTML",
            reply_markup=ai_control_keyboard(),
        )
    except Exception as e:
        logger.exception("Error parsing resume text: %s", e)
        await wait_msg.edit_text(f"❌ Ошибка: {e}")


@router.callback_query(F.data == "ai:download_memory")
async def cb_download_memory(callback: CallbackQuery) -> None:
    """Скачивание файла глубокой памяти агента agent_memory.json."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    file_path = memory_manager.file_path
    if not file_path.exists():
        await callback.message.answer("Файл памяти ещё не создан.")
        return

    doc = FSInputFile(str(file_path), filename="agent_memory.json")
    await callback.message.answer_document(
        document=doc,
        caption="🧠 <b>Файл глубокой памяти агента (JSON)</b>\n<i>Содержит все ваши капризы, стек, правила и профиль соискателя.</i>",
        parse_mode="HTML",
    )
    await callback.answer()


@router.callback_query(F.data == "ai:clear_answers")
async def cb_clear_answers(callback: CallbackQuery) -> None:
    """Сброс выученных ответов для форм."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    count = memory_manager.clear_form_answers()
    await callback.answer(f"Сброшено ответов: {count}", show_alert=True)
    text = memory_manager.get_formatted_profile()
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=profile_keyboard())


@router.callback_query(F.data == "ai:whims")
async def cb_ai_whims(callback: CallbackQuery) -> None:
    """Просмотр капризов из панели."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    text = memory_manager.get_formatted_summary()
    back_kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="🔙 Назад в Пульт Qwen", callback_data="ai:panel")]]
    )
    await callback.message.edit_text(text, parse_mode="HTML", reply_markup=back_kb)


@router.callback_query(F.data == "ai:edit_github")
async def cb_edit_github(callback: CallbackQuery, state: FSMContext) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    await state.set_state(AdminStates.waiting_for_github)
    await callback.message.answer("🔗 <b>Отправь сообщением новую ссылку на свой GitHub:</b>", parse_mode="HTML")
    await callback.answer()


@router.message(AdminStates.waiting_for_github, F.text)
async def handle_github_input(message: Message, state: FSMContext) -> None:
    if not _is_admin(message.from_user.id):
        return

    memory_manager.update_profile_facts({"github": message.text.strip()})
    await state.clear()
    await message.answer(
        f"✅ GitHub обновлён на: <code>{message.text.strip()}</code>",
        parse_mode="HTML",
        reply_markup=profile_keyboard(),
    )


@router.callback_query(F.data == "ai:edit_contacts")
async def cb_edit_contacts(callback: CallbackQuery, state: FSMContext) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    await state.set_state(AdminStates.waiting_for_contacts)
    await callback.message.answer(
        "📱 <b>Отправь контакты в формате:</b>\n"
        "<code>email: artem@example.com | telegram: @myname | phone: +1234567</code>",
        parse_mode="HTML",
    )
    await callback.answer()


@router.message(AdminStates.waiting_for_contacts, F.text)
async def handle_contacts_input(message: Message, state: FSMContext) -> None:
    if not _is_admin(message.from_user.id):
        return

    contacts = memory_manager.get_profile_facts().get("contacts", {})
    for part in message.text.split("|"):
        if ":" in part:
            k, v = part.split(":", 1)
            contacts[k.strip().lower()] = v.strip()

    memory_manager.update_profile_facts({"contacts": contacts})
    await state.clear()
    await message.answer(
        "✅ Контакты успешно обновлены!",
        reply_markup=profile_keyboard(),
    )


@router.message(Command("stats"))
async def cmd_stats(message: Message) -> None:
    if not _is_admin(message.from_user.id):
        await message.answer("Эта команда доступна только администраторам.")
        return

    async with async_session() as session:
        repo = Repository(session)
        sources = await repo.get_all_sources()
        orders = await repo.get_recent_orders(limit=1000)
        users = await repo.get_active_users()

    audit_stats = await excel_logger.get_stats()
    source_label = memory_manager.get_source_mode_label()

    await message.answer(
        f"📊 <b>Статистика системы</b>\n\n"
        f"📡 Источников TG: <b>{len(sources)}</b>\n"
        f"📋 Заказов в базе: <b>{len(orders)}+</b>\n"
        f"👥 Подписчиков: <b>{len(users)}</b>\n"
        f"🌐 <b>Режим источников:</b> {source_label}\n\n"
        f"🤖 <b>ИИ-Аудит (Excel):</b>\n"
        f"  • Всего оценено: <b>{audit_stats.get('total', 0)}</b>\n"
        f"  • ✅ Одобрено: <b>{audit_stats.get('approved', 0)}</b>\n"
        f"  • ❌ Отклонено: <b>{audit_stats.get('rejected', 0)}</b>\n\n"
        f"<i>💡 Для скачивания отчёта используй /excel, для пульта ИИ используй /ai</i>",
        parse_mode="HTML",
    )


@router.message(Command("excel"))
@router.message(Command("audit"))
async def cmd_excel(message: Message) -> None:
    """Отправляет актуальный Excel-файл аудита вердиктов прямо в чат Telegram."""
    if not _is_admin(message.from_user.id):
        await message.answer("Эта команда доступна только администраторам.")
        return

    stats = await excel_logger.get_stats()
    file_path = Path(stats.get("file_path", excel_logger.file_path))

    if not file_path.exists():
        await message.answer("Таблица аудита ещё не создана или пуста.")
        return

    caption = (
        "📊 <b>Актуальный Excel-аудит вердиктов Qwen</b>\n\n"
        f"Всего проверено: <b>{stats.get('total', 0)}</b>\n"
        f"✅ Одобрено: <b>{stats.get('approved', 0)}</b>\n"
        f"❌ Отклонено: <b>{stats.get('rejected', 0)}</b>\n"
        f"💾 Размер: <b>{stats.get('file_size_kb', 0)} КБ</b>\n\n"
        "<i>Таблица отформатирована: цветные статусы, ссылки, краткие выжимки и причины вердиктов.</i>"
    )

    doc = FSInputFile(path=str(file_path), filename="llm_audit_log.xlsx")
    await message.answer_document(
        document=doc,
        caption=caption,
        parse_mode="HTML",
    )


@router.callback_query(F.data == "admin:get_excel")
async def cb_get_excel(callback: CallbackQuery) -> None:
    """Отправка Excel по клику на inline-кнопку под вакансией."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    await callback.answer("Подготавливаю актуальный отчёт...")
    stats = await excel_logger.get_stats()
    file_path = Path(stats.get("file_path", excel_logger.file_path))

    if not file_path.exists():
        await callback.message.answer("Таблица аудита ещё не создана.")
        return

    caption = (
        "📊 <b>Актуальный Excel-аудит вердиктов Qwen</b>\n\n"
        f"Всего проверено: <b>{stats.get('total', 0)}</b>\n"
        f"✅ Одобрено: <b>{stats.get('approved', 0)}</b>\n"
        f"❌ Отклонено: <b>{stats.get('rejected', 0)}</b>\n"
        f"💾 Размер: <b>{stats.get('file_size_kb', 0)} КБ</b>"
    )

    doc = FSInputFile(path=str(file_path), filename="llm_audit_log.xlsx")
    await callback.message.answer_document(
        document=doc,
        caption=caption,
        parse_mode="HTML",
    )


@router.message(Command("sources"))
@router.message(Command("mode"))
async def cmd_sources(message: Message) -> None:
    """Управление разделением вакансий: Сайты vs Telegram."""
    if not _is_admin(message.from_user.id):
        await message.answer("Эта команда доступна только администраторам.")
        return

    current_label = memory_manager.get_source_mode_label()
    text = (
        "🌐 <b>Настройка источников вакансий</b>\n\n"
        f"Текущий режим: <b>{current_label}</b>\n\n"
        "Выбери, откуда бот должен присылать вакансии:"
    )

    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="🌐 Все (ТГ + Сайты)", callback_data="admin:source:ALL"),
            ],
            [
                InlineKeyboardButton(text="🌐 Только Сайты (Job boards)", callback_data="admin:source:WEB_ONLY"),
            ],
            [
                InlineKeyboardButton(text="✈️ Только Telegram каналы", callback_data="admin:source:TG_ONLY"),
            ],
        ]
    )
    await message.answer(text, parse_mode="HTML", reply_markup=kb)


@router.callback_query(F.data.startswith("admin:source:"))
async def cb_set_source_mode(callback: CallbackQuery) -> None:
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    new_mode = callback.data.split(":")[-1]
    memory_manager.set_source_mode(new_mode)
    label = memory_manager.get_source_mode_label()

    await callback.answer(f"Режим переключен: {label}")
    await callback.message.edit_text(
        f"🌐 <b>Режим источников обновлён!</b>\n\nТекущий фильтр: <b>{label}</b>",
        parse_mode="HTML",
    )


@router.callback_query(F.data == "admin:sources:toggle")
async def cb_toggle_source_mode(callback: CallbackQuery) -> None:
    """Быстрое цикличное переключение источника под карточкой вакансии."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    _, label = memory_manager.toggle_source_mode()
    await callback.answer(f"Режим переключен:\n{label}", show_alert=True)


@router.callback_query(F.data.startswith("apply:"))
async def cb_apply_to_job(callback: CallbackQuery) -> None:
    """Запуск Робо-руки для отклика на вакансию через браузер."""
    if not _is_admin(callback.from_user.id):
        await callback.answer("Только для администраторов", show_alert=True)
        return

    job_hash = callback.data.split(":", 1)[1]
    cached = getattr(robo_applicant, "job_cache", {}).get(job_hash)

    if not cached:
        await callback.answer("Ссылка на вакансию устарела, открой сайт напрямую.", show_alert=True)
        return

    if len(cached) >= 3:
        title, url, salary = cached[0], cached[1], cached[2]
    else:
        title, url, salary = cached[0], cached[1], ""

    await callback.answer("🚀 Запускаю Робо-руку Playwright...")

    # Запускаем фоновую задачу заполнения формы
    asyncio.create_task(
        robo_applicant.apply_to_job(
            job_url=url,
            job_title=title,
            job_salary=salary,
            bot=callback.bot,
            admin_id=callback.from_user.id,
        )
    )


@router.message(Command("whims"))
@router.message(Command("memory"))
async def cmd_whims(message: Message) -> None:
    """Выводит текущие критерии поиска («капризы») и профиль агента."""
    if not _is_admin(message.from_user.id):
        await message.answer("Эта команда доступна только администраторам.")
        return

    text = memory_manager.get_formatted_summary()
    await message.answer(text, parse_mode="HTML")


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    """Проверка состояния ИИ, ПК и сборщиков."""
    if not _is_admin(message.from_user.id):
        await message.answer("Эта команда доступна только администраторам.")
        return

    sleep_status = "🛡️ Активен (ПК не уснёт)" if system_keeper._active else "⚪ Не активен"
    audit_stats = await excel_logger.get_stats()
    source_label = memory_manager.get_source_mode_label()

    await message.answer(
        f"⚙️ <b>Статус ИИ-Ассистента</b>\n\n"
        f"🤖 Модель: <b>{llm_client.model}</b> (Ollama)\n"
        f"🖥 Режим сна Windows: <b>{sleep_status}</b>\n"
        f"🌐 Режим источников: <b>{source_label}</b>\n"
        f"📁 Файл памяти: <code>{memory_manager.file_path.name}</code>\n"
        f"📊 Аудит записей: <b>{audit_stats.get('total', 0)}</b>\n",
        parse_mode="HTML",
    )


@router.message(F.text)
async def handle_admin_text_input(message: Message) -> None:
    """Обрабатывает ответы на вопросы Робо-руки или текстовые капризы."""
    if not _is_admin(message.from_user.id):
        return

    # 1. Проверяем, ждёт ли Робо-рука ответ на поле формы сайта
    if robo_applicant.has_pending_question(message.from_user.id):
        robo_applicant.resolve_pending_question(message.from_user.id, message.text)
        await message.answer(
            f"✅ <i>Ответ принят! Вношу в ячейку на сайте...</i>",
            parse_mode="HTML",
        )
        return

    # 2. Если сообщение начинается со слов обучения памяти
    text_lower = message.text.lower()
    if text_lower.startswith("запомни") or text_lower.startswith("память:"):
        wait_msg = await message.answer(
            "🧠 <i>Qwen анализирует инструкцию и обновляет память...</i>", parse_mode="HTML"
        )
        try:
            reply = await llm_client.update_memory_from_user_message(message.text)
            await wait_msg.edit_text(
                f"<b>Ответ ИИ-Ассистента:</b>\n\n{reply}\n\n<i>Проверить текущие правила: /whims</i>",
                parse_mode="HTML",
            )
        except Exception as e:
            logger.exception("Failed to update memory via chat: %s", e)
            await wait_msg.edit_text(f"❌ Ошибка обновления памяти: {e}")
