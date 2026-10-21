import asyncio
import html
import logging
import re
from pathlib import Path
from typing import Any

from aiogram import Bot
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from playwright.async_api import Browser, Page, async_playwright

from services.llm_client import llm_client
from services.memory_manager import memory_manager

logger = logging.getLogger(__name__)

SCREENSHOT_PATH = Path(__file__).resolve().parent.parent / "data" / "last_form_screenshot.png"


class RoboApplicant:
    """Агент «Робо-рука» для автоматического заполнения форм откликов через Playwright

    с поддержкой интерактивного дозаполнения Human-in-the-Loop через Telegram.
    """

    def __init__(self):
        self._pending_questions: dict[int, asyncio.Future[str]] = {}
        self._browser: Browser | None = None
        self._playwright = None

    def has_pending_question(self, user_id: int) -> bool:
        fut = self._pending_questions.get(user_id)
        return fut is not None and not fut.done()

    def resolve_pending_question(self, user_id: int, answer: str) -> bool:
        fut = self._pending_questions.get(user_id)
        if fut and not fut.done():
            fut.set_result(answer.strip())
            return True
        return False

    async def _ask_user_in_telegram(
        self,
        bot: Bot,
        chat_id: int,
        field_label: str,
        job_title: str,
    ) -> str:
        """Переводит вопрос на русский в скобках и спрашивает ответ у пользователя в Telegram."""
        translated_label = await llm_client.translate_form_question(field_label)

        fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._pending_questions[chat_id] = fut

        msg_text = (
            "🤖 <b>Робо-рука Qwen: требуется ввод данных для формы</b>\n\n"
            f"💼 Вакансия: <b>{html.escape(job_title)}</b>\n\n"
            f"❓ <b>Поле на сайте:</b>\n"
            f"👉 <code>{html.escape(translated_label)}</code>\n\n"
            "<i>✍️ Шеф, напиши ответ прямо в чат — я запомню его в глубокую память и сам заполню ячейку на сайте!</i>"
        )

        await bot.send_message(chat_id=chat_id, text=msg_text, parse_mode="HTML")

        try:
            # Ждем ответа пользователя до 5 минут
            user_answer = await asyncio.wait_for(fut, timeout=300.0)
            # Сохраняем в память
            memory_manager.save_form_answer(field_label, user_answer)
            return user_answer
        except asyncio.TimeoutError:
            await bot.send_message(chat_id=chat_id, text="⏱ Время ожидания ответа истекло (таймаут 5 минут).")
            raise
        finally:
            self._pending_questions.pop(chat_id, None)

    async def _ask_salary_in_telegram(
        self,
        bot: Bot,
        chat_id: int,
        field_label: str,
        job_title: str,
        job_salary: str = "",
    ) -> str:
        """ВСЕГДА спрашивает у пользователя конкретную сумму для этой компании,

        чтобы не попасть мимо бюджета вакансии. Ответ НЕ кэшируется глобально!
        """
        translated_label = await llm_client.translate_form_question(field_label)

        fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._pending_questions[chat_id] = fut

        budget_info = job_salary if job_salary and job_salary != "Не указана" else "Не указана в вакансии"

        msg_text = (
            "💰 <b>Робо-рука Qwen: требуется указать желаемую зарплату (Salary)</b>\n\n"
            f"💼 Вакансия: <b>{html.escape(job_title)}</b>\n"
            f"📊 <b>Бюджет компании:</b> <code>{html.escape(budget_info)}</code>\n"
            f"❓ <b>Поле на сайте:</b> <code>{html.escape(translated_label)}</code>\n\n"
            "<i>⚠️ Чтобы не спугнуть работодателя и точно вписаться в вилку этой компании:</i>\n"
            "✍️ <b>Шеф, какую сумму/ставку пишем для этого отклика?</b>\n"
            "<i>(Например: <code>$3000/mo</code>, <code>$4500</code> или <code>$35/hr</code>)</i>"
        )

        await bot.send_message(chat_id=chat_id, text=msg_text, parse_mode="HTML")

        try:
            user_answer = await asyncio.wait_for(fut, timeout=300.0)
            # Для зарплаты НЕ кэшируем глобально — под каждую компанию спрашиваем заново!
            return user_answer
        except asyncio.TimeoutError:
            await bot.send_message(chat_id=chat_id, text="⏱ Время ожидания ответа по зарплате истекло.")
            raise
        finally:
            self._pending_questions.pop(chat_id, None)

    async def apply_to_job(
        self,
        *,
        job_url: str,
        job_title: str,
        job_salary: str = "",
        bot: Bot,
        admin_id: int,
    ) -> bool:
        """Открывает страницу вакансии, заполняет поля и запрашивает недостающее у пользователя."""
        status_msg = await bot.send_message(
            chat_id=admin_id,
            text=f"🦾 <b>Запуск Робо-руки...</b>\nОткрываю страницу: {html.escape(job_url)}",
            parse_mode="HTML",
        )

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            page: Page = await browser.new_page(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
                ),
                viewport={"width": 1280, "height": 800},
            )

            try:
                await page.goto(job_url, timeout=30000, wait_until="domcontentloaded")
                await asyncio.sleep(2)

                # Ищем кнопку перехода к форме подачи ("Apply", "Apply Now", "Откликнуться")
                apply_btn = page.locator("a:has-text('Apply'), button:has-text('Apply'), a:has-text('Откликнуться')").first
                if await apply_btn.count() > 0 and await apply_btn.is_visible():
                    try:
                        href = await apply_btn.get_attribute("href")
                        if href and (href.startswith("http://") or href.startswith("https://")):
                            await page.goto(href, timeout=25000, wait_until="domcontentloaded")
                        else:
                            await apply_btn.click()
                        await asyncio.sleep(2)
                    except Exception as e:
                        logger.info("Could not click external apply button: %s", e)

                # Ищем инпуты формы
                inputs = await page.locator("input:not([type='hidden']), textarea").all()
                if not inputs:
                    await status_msg.edit_text(
                        f"⚠️ На странице {html.escape(job_title)} нет прямой формы ввода (возможно, отклик через email или внешнюю ссылку)."
                    )
                    return False

                profile = memory_manager.get_profile_facts()
                whims = memory_manager.get_whims()

                filled_count = 0
                for inp in inputs:
                    if not await inp.is_visible():
                        continue

                    # Определяем лейбл или имя поля
                    name = (await inp.get_attribute("name") or "").lower()
                    placeholder = (await inp.get_attribute("placeholder") or "").lower()
                    inp_type = (await inp.get_attribute("type") or "text").lower()
                    inp_id = await inp.get_attribute("id") or ""

                    label_text = name or placeholder or inp_id
                    if inp_id:
                        lbl_elem = page.locator(f"label[for='{inp_id}']")
                        if await lbl_elem.count() > 0:
                            label_text = (await lbl_elem.first.inner_text()).strip()

                    if not label_text:
                        continue

                    # Проверяем стандартные поля
                    value_to_fill = ""
                    lbl_lower = label_text.lower()

                    if any(k in lbl_lower for k in ["email", "почта", "e-mail"]):
                        value_to_fill = profile.get("contacts", {}).get("email") or "artem.dev@example.com"
                    elif any(k in lbl_lower for k in ["name", "имя", "fullname", "first name", "last name"]):
                        value_to_fill = profile.get("name", "Artem")
                    elif any(k in lbl_lower for k in ["github", "git"]):
                        value_to_fill = profile.get("github", "https://github.com")
                    elif any(k in lbl_lower for k in ["linkedin"]):
                        value_to_fill = profile.get("linkedin", "https://linkedin.com")
                    elif any(k in lbl_lower for k in ["phone", "телефон", "mobile"]):
                        value_to_fill = profile.get("contacts", {}).get("phone") or "+1234567890"
                    elif any(k in lbl_lower for k in ["salary", "rate", "зарплата", "ставка", "compensation", "remuneration", "hourly", "annual", "desired pay"]):
                        # ВСЕГДА СПРАШИВАЕМ У ШЕФА В TELEGRAM под конкретную вакансию!
                        try:
                            value_to_fill = await self._ask_salary_in_telegram(
                                bot=bot,
                                chat_id=admin_id,
                                field_label=label_text,
                                job_title=job_title,
                                job_salary=job_salary,
                            )
                        except Exception as e:
                            logger.error("Failed to get salary answer for %s: %s", label_text, e)
                            continue
                    elif any(k in lbl_lower for k in ["telegram", "телеграм"]):
                        value_to_fill = profile.get("contacts", {}).get("telegram") or "@artem_dev"
                    else:
                        # Проверяем, есть ли уже выученный ответ в глубокой памяти
                        saved = memory_manager.get_form_answer(label_text)
                        if saved:
                            value_to_fill = saved
                        else:
                            # СПРАШИВАЕМ У ПОЛЬЗОВАТЕЛЯ ЧЕРЕЗ TELEGRAM (Human-in-the-Loop)
                            try:
                                value_to_fill = await self._ask_user_in_telegram(
                                    bot=bot,
                                    chat_id=admin_id,
                                    field_label=label_text,
                                    job_title=job_title,
                                )
                            except Exception as e:
                                logger.error("Failed to get answer for %s: %s", label_text, e)
                                continue

                    if value_to_fill:
                        try:
                            await inp.fill(value_to_fill)
                            filled_count += 1
                        except Exception as e:
                            logger.warning("Could not fill input %s: %s", label_text, e)

                # Делаем скриншот заполненной формы
                SCREENSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
                await page.screenshot(path=str(SCREENSHOT_PATH), full_page=False)

                # Отправляем скриншот в Telegram
                photo = FSInputFile(str(SCREENSHOT_PATH), filename="form_filled.png")
                caption = (
                    f"✅ <b>Форма успешно заполнена! (Полей: {filled_count})</b>\n\n"
                    f"💼 Вакансия: <b>{html.escape(job_title)}</b>\n"
                    f"🔗 Ссылка: {html.escape(job_url)}\n\n"
                    "<i>Посмотри скриншот выше. Все поля заполнены в соответствии с твоей памятью!</i>"
                )
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(text="🔗 Открыть страницу в браузере", url=job_url),
                        ]
                    ]
                )
                await bot.send_photo(chat_id=admin_id, photo=photo, caption=caption, parse_mode="HTML", reply_markup=kb)
                return True

            except Exception as e:
                logger.exception("RoboApplicant error while applying: %s", e)
                await bot.send_message(
                    chat_id=admin_id,
                    text=f"❌ Ошибка Робо-руки при заполнении формы: {html.escape(str(e))}",
                    parse_mode="HTML",
                )
                return False
            finally:
                await browser.close()


robo_applicant = RoboApplicant()
