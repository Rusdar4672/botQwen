import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MEMORY_FILE_PATH = Path(__file__).resolve().parent.parent / "data" / "agent_memory.json"

DEFAULT_MEMORY: dict[str, Any] = {
    "version": "1.0",
    "updated_at": "",
    "whims": {
        "roles": [
            "Go Developer",
            "Golang Engineer",
            "Python Developer",
            "Backend Engineer",
            "Fullstack (Go/Python)",
        ],
        "technologies": [
            "Go",
            "Golang",
            "Python",
            "ClickHouse",
            "PostgreSQL",
            "Docker",
            "gRPC",
            "Redis",
            "Kafka",
            "Kubernetes",
        ],
        "excluded_technologies": [
            "1C",
            "Bitrix",
            "Wordpress",
            "PHP",
            "Frontend only",
            "Junior",
            "Intern",
        ],
        "work_format": "Remote (Полная удаленка)",
        "timezone": "UTC+3 (Возможность работать из часового пояса UTC+3 / гибкие часы)",
        "contract_types": [
            "B2B",
            "Contractor",
            "Outstaff",
            "ИП",
            "Direct Contract",
            "Freelance",
        ],
        "currency": ["USD", "EUR", "Crypto", "USDT", "USDC"],
        "min_salary_usd": 3000,
        "custom_rules": [
            "Строго удаленная работа (Remote, no on-site)",
            "Возможность работать из UTC+3 без ограничений по геолокации",
            "Без ограничений 'US/EU citizens only' или обязательного нахождения в США/ЕС",
            "Оплата в валюте (USD/EUR) или криптовалюте",
            "Стек: Go (Golang) и/или Python на бэкенде",
            "B2B контракт или работа как независимый подрядчик (Contractor)",
        ],
    },
    "profile_facts": {
        "name": "Artem",
        "title": "Senior Backend Developer (Go / Python)",
        "experience_years": "5+",
        "github": "https://github.com",
        "contacts": {"telegram": ""},
        "form_answers": {
            "work_authorization": "Independent Contractor / B2B outside US/EU",
            "preferred_currency": "USD / USDT",
            "timezone": "UTC+3",
            "availability": "Ready to start in 1-2 weeks",
        },
    },
    "feed_settings": {
        "source_mode": "ALL",  # "ALL" (Все) | "TG_ONLY" (Только TG) | "WEB_ONLY" (Только Сайты)
        "min_match_score": 50,  # Минимальный порог отбора (по умолчанию >= 50%)
    },
}


class MemoryManager:
    """Управляет глубокой памятью агента, сохраняя критерии и факты в JSON-файл."""

    def __init__(self, file_path: Path = MEMORY_FILE_PATH):
        self.file_path = file_path
        self._memory = self._load()

    def _load(self) -> dict[str, Any]:
        if not self.file_path.exists():
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            self._save_raw(DEFAULT_MEMORY)
            return json.loads(json.dumps(DEFAULT_MEMORY))

        try:
            with open(self.file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                # Мержим дефолтные поля на случай если каких-то ключей нет
                for key, val in DEFAULT_MEMORY.items():
                    if key not in data:
                        data[key] = val
                return data
        except Exception as e:
            logger.error("Failed to load memory file %s: %s. Using default memory.", self.file_path, e)
            return json.loads(json.dumps(DEFAULT_MEMORY))

    def _save_raw(self, data: dict[str, Any]) -> None:
        from datetime import datetime, timezone
        data["updated_at"] = datetime.now(timezone.utc).isoformat()
        temp_file = self.file_path.with_suffix(".tmp")
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        temp_file.replace(self.file_path)

    def reload(self) -> dict[str, Any]:
        self._memory = self._load()
        return self._memory

    def get_data(self) -> dict[str, Any]:
        return self._memory

    def get_whims(self) -> dict[str, Any]:
        return self._memory.get("whims", {})

    def get_profile_facts(self) -> dict[str, Any]:
        return self._memory.get("profile_facts", {})

    def update_whims(self, updates: dict[str, Any]) -> None:
        whims = self._memory.setdefault("whims", {})
        whims.update(updates)
        self._save_raw(self._memory)
        logger.info("Updated whims: %s", list(updates.keys()))

    def update_rule(self, rule_text: str) -> None:
        custom_rules = self._memory.setdefault("whims", {}).setdefault("custom_rules", [])
        if rule_text not in custom_rules:
            custom_rules.append(rule_text)
            self._save_raw(self._memory)

    def remove_rule(self, rule_text: str) -> bool:
        custom_rules = self._memory.setdefault("whims", {}).setdefault("custom_rules", [])
        if rule_text in custom_rules:
            custom_rules.remove(rule_text)
            self._save_raw(self._memory)
            return True
        return False

    def add_technology(self, tech: str) -> None:
        techs = self._memory.setdefault("whims", {}).setdefault("technologies", [])
        if tech not in techs:
            techs.append(tech)
            self._save_raw(self._memory)

    def remove_technology(self, tech: str) -> bool:
        techs = self._memory.setdefault("whims", {}).setdefault("technologies", [])
        if tech in techs:
            techs.remove(tech)
            self._save_raw(self._memory)
            return True
        return False

    def save_form_answer(self, question: str, answer: str) -> None:
        """Сохраняет выученный ответ на вопрос формы регистрации."""
        answers = self._memory.setdefault("profile_facts", {}).setdefault("form_answers", {})
        answers[question.strip()] = answer.strip()
        self._save_raw(self._memory)
        logger.info("Saved learned form answer for '%s'", question)

    def get_form_answer(self, question: str) -> str | None:
        answers = self._memory.get("profile_facts", {}).get("form_answers", {})
        q_lower = question.lower().strip()
        for k, v in answers.items():
            if k.lower() in q_lower or q_lower in k.lower():
                return v
        return None

    def get_source_mode(self) -> str:
        """Возвращает текущий режим источников: 'ALL', 'TG_ONLY', 'WEB_ONLY'."""
        feed = self._memory.setdefault("feed_settings", {})
        return feed.get("source_mode", "ALL")

    def set_source_mode(self, mode: str) -> None:
        if mode not in ("ALL", "TG_ONLY", "WEB_ONLY"):
            mode = "ALL"
        feed = self._memory.setdefault("feed_settings", {})
        feed["source_mode"] = mode
        self._save_raw(self._memory)
        logger.info("Source mode set to: %s", mode)

    def toggle_source_mode(self) -> tuple[str, str]:
        """Циклически переключает режим: ALL -> WEB_ONLY -> TG_ONLY -> ALL."""
        current = self.get_source_mode()
        transitions = {
            "ALL": "WEB_ONLY",
            "WEB_ONLY": "TG_ONLY",
            "TG_ONLY": "ALL",
        }
        next_mode = transitions.get(current, "ALL")
        self.set_source_mode(next_mode)
        return next_mode, self.get_source_mode_label()

    def get_source_mode_label(self) -> str:
        mode = self.get_source_mode()
        labels = {
            "ALL": "🌐 Все (ТГ + Сайты)",
            "WEB_ONLY": "🌐 Только Сайты (Job boards)",
            "TG_ONLY": "✈️ Только Telegram каналы",
        }
        return labels.get(mode, "🌐 Все (ТГ + Сайты)")

    def get_min_match_score(self) -> int:
        feed = self._memory.setdefault("feed_settings", {})
        return int(feed.get("min_match_score", 50))

    def set_min_match_score(self, score: int) -> None:
        feed = self._memory.setdefault("feed_settings", {})
        feed["min_match_score"] = max(0, min(100, int(score)))
        self._save_raw(self._memory)
        logger.info("Min match score set to %s%%", score)

    def get_min_salary(self) -> int:
        whims = self._memory.setdefault("whims", {})
        return int(whims.get("min_salary_usd", 2000))

    def set_min_salary(self, salary: int) -> None:
        whims = self._memory.setdefault("whims", {})
        whims["min_salary_usd"] = max(0, int(salary))
        self._save_raw(self._memory)
        logger.info("Min salary set to $%s", salary)

    def get_site_poll_interval(self) -> int:
        feed = self._memory.setdefault("feed_settings", {})
        return int(feed.get("poll_interval_seconds", 1800))

    def set_site_poll_interval(self, seconds: int) -> None:
        feed = self._memory.setdefault("feed_settings", {})
        feed["poll_interval_seconds"] = max(300, int(seconds))
        self._save_raw(self._memory)
        logger.info("Site poll interval set to %s seconds", seconds)

    def get_prompt_context(self) -> str:
        """Возвращает форматированный блок правил для вставки в системный промпт LLM."""
        whims = self.get_whims()
        roles = ", ".join(whims.get("roles", []))
        techs = ", ".join(whims.get("technologies", []))
        excluded = ", ".join(whims.get("excluded_technologies", []))
        contracts = ", ".join(whims.get("contract_types", []))
        currencies = ", ".join(whims.get("currency", []))
        min_salary = whims.get("min_salary_usd", 3000)
        rules = "\n".join(f"- {r}" for r in whims.get("custom_rules", []))

        return f"""
ЦЕЛЕВЫЕ ТРЕБОВАНИЯ И «КАПРИЗЫ» СОИСКАТЕЛЯ:
1. Роли: {roles}
2. Основной стек: {techs}
3. Исключенный стек (НЕТ): {excluded}
4. Формат: {whims.get('work_format', 'Remote')}
5. Часовой пояс: {whims.get('timezone', 'UTC+3')}
6. Типы контрактов: {contracts}
7. Валюты: {currencies} (Минимум: ${min_salary}/мес, если указано)
8. Жёсткие правила отбора:
{rules}
""".strip()

    def get_formatted_summary(self) -> str:
        """Красивый текст для вывода в Telegram по команде /whims."""
        whims = self.get_whims()
        profile = self.get_profile_facts()

        roles = ", ".join(whims.get("roles", []))
        techs = ", ".join(whims.get("technologies", []))
        excluded = ", ".join(whims.get("excluded_technologies", []))
        rules = "\n".join(f"  • {r}" for r in whims.get("custom_rules", []))

        answers_count = len(profile.get("form_answers", {}))

        return (
            "🧠 <b>Глубокая память и Капризы ИИ</b>\n\n"
            f"🎯 <b>Целевые роли:</b> {roles}\n"
            f"🛠 <b>Стек:</b> {techs}\n"
            f"🚫 <b>Стоп-стек:</b> {excluded}\n"
            f"🌍 <b>Формат:</b> {whims.get('work_format', 'Remote')}\n"
            f"⏰ <b>Таймзона:</b> {whims.get('timezone', 'UTC+3')}\n"
            f"💵 <b>Минимум:</b> ${whims.get('min_salary_usd', 3000)}/мес ({', '.join(whims.get('currency', []))})\n\n"
            f"📋 <b>Жёсткие правила:</b>\n{rules}\n\n"
            f"🤖 <b>Выученных ответов для форм:</b> {answers_count}\n\n"
            "<i>💡 Чтобы обновить правила, просто напиши мне сообщение:\n"
            "«Запомни: добавь в стек ClickHouse» или «Запомни: исключи PHP»</i>"
        )

    def get_resume_path(self) -> Path:
        return self.file_path.parent / "resume.pdf"

    def has_resume(self) -> bool:
        return self.get_resume_path().exists() or bool(
            self.get_profile_facts().get("resume_text")
        )

    def update_profile_facts(self, updates: dict[str, Any]) -> None:
        profile = self._memory.setdefault("profile_facts", {})
        profile.update(updates)
        self._save_raw(self._memory)
        logger.info("Updated profile facts: %s", list(updates.keys()))

    def clear_form_answers(self) -> int:
        profile = self._memory.setdefault("profile_facts", {})
        count = len(profile.get("form_answers", {}))
        profile["form_answers"] = {}
        self._save_raw(self._memory)
        logger.info("Cleared %s learned form answers", count)
        return count

    def get_formatted_profile(self) -> str:
        """Форматирует карточку профиля соискателя для вывода в Telegram."""
        profile = self.get_profile_facts()
        whims = self.get_whims()

        name = profile.get("name", "Artem")
        title = profile.get("title", "Senior Go / Python Developer")
        github = profile.get("github", "https://github.com")
        linkedin = profile.get("linkedin", "Не указан")
        contacts = profile.get("contacts", {})
        telegram = contacts.get("telegram") or "@artem_dev"
        email = contacts.get("email") or "Не указан"
        phone = contacts.get("phone") or "Не указан"

        resume_status = "✅ Загружено (файл data/resume.pdf)" if self.has_resume() else "❌ Не загружено"
        answers_count = len(profile.get("form_answers", {}))

        return (
            "👤 <b>Профиль соискателя (Память агента)</b>\n\n"
            f"👤 <b>Имя:</b> {name}\n"
            f"💼 <b>Позиция:</b> {title}\n"
            f"📄 <b>Резюме для откликов:</b> {resume_status}\n\n"
            f"🔗 <b>GitHub:</b> {github}\n"
            f"💼 <b>LinkedIn:</b> {linkedin}\n"
            f"✉️ <b>Email:</b> {email}\n"
            f"📱 <b>Телефон:</b> {phone}\n"
            f"✈️ <b>Telegram:</b> {telegram}\n\n"
            f"💰 <b>Минимальная ставка:</b> ${whims.get('min_salary_usd', 4500)}/мес (B2B)\n"
            f"🤖 <b>Сохранённых ответов на вопросы форм:</b> {answers_count}\n\n"
            "<i>Для изменения данных используй кнопки ниже или просто напиши боту: «Запомни: мой гитхаб https://github.com/...»</i>"
        )


memory_manager = MemoryManager()
