import asyncio
import html
import logging
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config.settings import settings
from services.excel_logger import excel_logger
from services.llm_client import llm_client
from services.memory_manager import memory_manager

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, application/xml, text/xml, */*",
}

# Ключевые слова для первичного быстрого отсева (Go / Python / Backend)
FAST_KEYWORDS = [
    r"\bgo\b",
    r"\bgolang\b",
    r"\bpython\b",
    r"\bbackend\b",
    r"\bback-end\b",
    r"\bsoftware engineer\b",
    r"\bdistributed\b",
]
FAST_REGEX = re.compile("|".join(FAST_KEYWORDS), re.IGNORECASE)


@dataclass
class RawJob:
    source_name: str
    job_id: str
    title: str
    company: str
    url: str
    description: str
    published_at: str = ""
    salary: str = ""
    tags: list[str] = None


class WebJobScraper:
    """Асинхронный сборщик вакансий с RemoteOK, CryptoJobsList и WeWorkRemotely."""

    def __init__(self, bot: Bot | None = None):
        self.bot = bot
        self._seen_file = Path(__file__).resolve().parent.parent / "data" / "scraped_seen_urls.txt"
        self._seen_urls: set[str] = self._load_seen_urls()
        self._is_running = False

    def _load_seen_urls(self) -> set[str]:
        seen = set()
        if self._seen_file.exists():
            try:
                for line in self._seen_file.read_text(encoding="utf-8").splitlines():
                    if line.strip():
                        seen.add(line.strip())
            except Exception as e:
                logger.error("Failed to read seen urls file: %s", e)

        # Подтягиваем уже оцененные вакансии из существующего Excel-аудита
        try:
            excel_path = self._seen_file.parent / "llm_audit_log.xlsx"
            if excel_path.exists():
                import openpyxl
                wb = openpyxl.load_workbook(excel_path, read_only=True)
                ws = wb.active
                for row in ws.iter_rows(min_row=2, values_only=True):
                    if len(row) > 3 and row[3] and row[3] != "-":
                        seen.add(str(row[3]).strip())
                wb.close()
        except Exception as e:
            logger.debug("Could not read excel for seen urls: %s", e)

        logger.info("Loaded %s previously seen job URLs", len(seen))
        return seen

    @property
    def seen_count(self) -> int:
        return len(self._seen_urls)

    def _mark_seen(self, url: str) -> None:
        self._seen_urls.add(url)
        try:
            self._seen_file.parent.mkdir(parents=True, exist_ok=True)
            with open(self._seen_file, "a", encoding="utf-8") as f:
                f.write(url + "\n")
        except Exception as e:
            logger.error("Failed to append seen url: %s", e)

    def clear_seen_urls(self) -> int:
        count = len(self._seen_urls)
        self._seen_urls.clear()
        if self._seen_file.exists():
            try:
                self._seen_file.unlink()
            except Exception as e:
                logger.error("Failed to delete seen file: %s", e)
        logger.info("Cleared %s seen job URLs from cache", count)
        return count

    def is_relevant_fast(self, title: str, text: str) -> bool:
        """Быстрый фильтр: отсекаем вакансии без упоминания Go/Python/Backend."""
        content = f"{title} {text}".lower()
        # Исключаем явный frontend/designer/sales
        if re.search(r"\b(ui/ux|designer|sales manager|copywriter|recruiter|hr)\b", content):
            if not ("golang" in content or "python" in content):
                return False
        return bool(FAST_REGEX.search(content))

    async def fetch_remoteok(self, client: httpx.AsyncClient) -> list[RawJob]:
        """Парсинг RemoteOK API."""
        jobs: list[RawJob] = []
        try:
            url = "https://remoteok.com/api"
            resp = await client.get(url, timeout=20.0)
            if resp.status_code != 200:
                logger.warning("RemoteOK returned status %s", resp.status_code)
                return jobs

            items = resp.json()
            # Первый элемент RemoteOK — это юридический дисклеймер
            if isinstance(items, list):
                for item in items[1:]:
                    job_id = str(item.get("id") or item.get("slug") or "")
                    title = item.get("position", "")
                    company = item.get("company", "")
                    apply_url = item.get("url") or f"https://remoteok.com/l/{job_id}"
                    desc = item.get("description", "")
                    tags = item.get("tags") or []
                    
                    salary_min = item.get("salary_min")
                    salary_max = item.get("salary_max")
                    salary = ""
                    if salary_min or salary_max:
                        salary = f"${salary_min or 0} - ${salary_max or 0} USD/yr"

                    jobs.append(
                        RawJob(
                            source_name="RemoteOK",
                            job_id=job_id,
                            title=f"{title} ({company})",
                            company=company,
                            url=apply_url,
                            description=desc,
                            salary=salary,
                            tags=tags,
                        )
                    )
            logger.info("RemoteOK: fetched %s jobs", len(jobs))
        except Exception as e:
            logger.error("Failed to fetch RemoteOK: %s", e)
        return jobs

    async def fetch_cryptojobslist(self, client: httpx.AsyncClient) -> list[RawJob]:
        """Парсинг RSS фида CryptoJobsList."""
        jobs: list[RawJob] = []
        try:
            url = "https://cryptojobslist.com/rss.xml"
            resp = await client.get(url, timeout=20.0, follow_redirects=True)
            if resp.status_code != 200:
                logger.warning("CryptoJobsList returned status %s", resp.status_code)
                return jobs

            root = ET.fromstring(resp.content)
            items = root.findall(".//item")
            for item in items:
                title = item.findtext("title") or ""
                link = item.findtext("link") or ""
                desc = item.findtext("description") or ""
                pub_date = item.findtext("pubDate") or ""

                jobs.append(
                    RawJob(
                        source_name="CryptoJobsList",
                        job_id=link,
                        title=title,
                        company="Web3/Crypto Company",
                        url=link,
                        description=desc,
                        published_at=pub_date,
                    )
                )
            logger.info("CryptoJobsList: fetched %s jobs", len(jobs))
        except Exception as e:
            logger.error("Failed to fetch CryptoJobsList: %s", e)
        return jobs

    async def fetch_weworkremotely(self, client: httpx.AsyncClient) -> list[RawJob]:
        """Парсинг WeWorkRemotely Backend RSS."""
        jobs: list[RawJob] = []
        try:
            url = "https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss"
            resp = await client.get(url, timeout=20.0, follow_redirects=True)
            if resp.status_code != 200:
                logger.warning("WeWorkRemotely returned status %s", resp.status_code)
                return jobs

            root = ET.fromstring(resp.content)
            items = root.findall(".//item")
            for item in items:
                title = item.findtext("title") or ""
                link = item.findtext("link") or ""
                desc = item.findtext("description") or ""
                pub_date = item.findtext("pubDate") or ""

                jobs.append(
                    RawJob(
                        source_name="WeWorkRemotely",
                        job_id=link,
                        title=title,
                        company="Remote Company",
                        url=link,
                        description=desc,
                        published_at=pub_date,
                    )
                )
            logger.info("WeWorkRemotely: fetched %s jobs", len(jobs))
        except Exception as e:
            logger.error("Failed to fetch WeWorkRemotely: %s", e)
        return jobs

    async def process_job(self, job: RawJob) -> None:
        """Оценивает вакансию через Qwen, логирует в Excel и уведомляет админов."""
        if job.url in self._seen_urls:
            return
        self._mark_seen(job.url)

        # 1. Быстрая фильтрация ключевиков
        if not self.is_relevant_fast(job.title, job.description):
            return

        # Чистим HTML-теги из описания
        clean_desc = re.sub(r"<[^>]+>", " ", job.description)
        clean_desc = html.unescape(clean_desc)
        clean_desc = re.sub(r"\s+", " ", clean_desc).strip()

        # 2. Глубокая оценка через Qwen (автоматически пишет в Excel)
        verdict = await llm_client.evaluate_vacancy(
            title=job.title,
            text=clean_desc,
            source_url=job.url,
        )

        logger.info(
            "[%s] Verdict for '%s': %s (Score: %s%%)",
            job.source_name,
            job.title[:30],
            verdict.verdict,
            verdict.match_score,
        )

        # 3. Если одобрено или балл >= порога (по умолчанию >= 50%) — отправляем в Telegram
        min_score = memory_manager.get_min_match_score()
        should_notify = verdict.is_approved or (verdict.match_score >= min_score)

        if should_notify and self.bot:
            mode = memory_manager.get_source_mode()
            if mode == "TG_ONLY":
                logger.info("Skip sending web job: source_mode is TG_ONLY")
                return
            await self._send_telegram_notification(job, verdict)

    async def _send_telegram_notification(self, job: RawJob, verdict: Any) -> None:
        """Отправляет структурированную карточку вакансии со сжатым описанием."""
        import hashlib
        job_hash = hashlib.md5(job.url.encode("utf-8")).hexdigest()[:12]
        
        # Сохраняем в кэш для кнопки «Откликнуться»
        from services.robo_applicant import robo_applicant
        if not hasattr(robo_applicant, "job_cache"):
            robo_applicant.job_cache = {}
        robo_applicant.job_cache[job_hash] = (job.title, job.url, verdict.salary)

        source_label = memory_manager.get_source_mode_label()
        status_header = (
            "🚀 <b>Одобренная Валютная Вакансия</b>"
            if verdict.match_score >= 75
            else f"⚡ <b>Подходящая Вакансия (Совпадение {verdict.match_score}%)</b>"
        )

        for admin_id in settings.admin_id_list:
            text = (
                f"{status_header}\n"
                f"<i>Источник: {html.escape(job.source_name)}</i>\n\n"
                f"🎯 <b>Позиция:</b> {html.escape(job.title)}\n"
                f"💰 <b>Вилка:</b> {html.escape(verdict.salary or 'По результатам собеседования')}\n"
                f"🛠 <b>Стек:</b> {html.escape(', '.join(verdict.technologies) if verdict.technologies else 'Go / Python')}\n"
                f"📊 <b>Совпадение:</b> <b>{verdict.match_score}%</b>\n\n"
                f"💡 <b>Краткое описание (TL;DR от Qwen):</b>\n"
                f"{html.escape(verdict.summary)}\n\n"
                f"📝 <b>Вердикт ИИ:</b>\n"
                f"<i>{html.escape(verdict.reason)}</i>\n"
            )

            kb = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(text="🔗 Открыть на сайте", url=job.url),
                        InlineKeyboardButton(
                            text="🤖 Откликнуться (Робо-рука)",
                            callback_data=f"apply:{job_hash}",
                        ),
                    ],
                    [
                        InlineKeyboardButton(
                            text=f"⚙️ Фильтр: {source_label}",
                            callback_data="admin:sources:toggle",
                        ),
                    ],
                    [
                        InlineKeyboardButton(
                            text="📊 Скачать Excel-аудит",
                            callback_data="admin:get_excel",
                        )
                    ],
                ]
            )

            try:
                await self.bot.send_message(
                    chat_id=admin_id,
                    text=text,
                    parse_mode="HTML",
                    reply_markup=kb,
                    disable_web_page_preview=True,
                )
            except Exception as e:
                logger.error("Failed to send TG alert to %s: %s", admin_id, e)

    async def run_once(self) -> int:
        """Один цикл сбора со всех площадок."""
        logger.info("Starting web scraper cycle...")
        async with httpx.AsyncClient(headers=HEADERS, timeout=30.0, follow_redirects=True) as client:
            remoteok_jobs, crypto_jobs, wwr_jobs = await asyncio.gather(
                self.fetch_remoteok(client),
                self.fetch_cryptojobslist(client),
                self.fetch_weworkremotely(client),
            )

        all_jobs = remoteok_jobs + crypto_jobs + wwr_jobs
        logger.info("Total fresh jobs scraped: %s", len(all_jobs))

        processed = 0
        for job in all_jobs:
            try:
                await self.process_job(job)
                processed += 1
                # Небольшая пауза, чтобы не перегружать локальную GPU
                await asyncio.sleep(0.5)
            except Exception as e:
                logger.error("Error processing job '%s': %s", job.title, e)

        return processed

    async def start_loop(self, interval_seconds: int = 1800) -> None:
        """Фоновый цикл сканирования джоб-бордов."""
        self._is_running = True
        logger.info("Web scraper loop started")
        while self._is_running:
            try:
                await self.run_once()
            except Exception as e:
                logger.exception("Web scraper loop encountered an error: %s", e)
            
            # Динамический интервал ожидания из памяти
            delay = memory_manager.get_site_poll_interval() if hasattr(memory_manager, "get_site_poll_interval") else interval_seconds
            for _ in range(int(delay)):
                if not self._is_running:
                    break
                await asyncio.sleep(1)

    def stop(self) -> None:
        self._is_running = False


web_job_scraper = WebJobScraper()
