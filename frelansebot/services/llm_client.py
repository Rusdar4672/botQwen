import json
import logging
from dataclasses import dataclass
from typing import Any

import httpx

from services.excel_logger import excel_logger
from services.memory_manager import memory_manager

logger = logging.getLogger(__name__)

OLLAMA_API_URL = "http://localhost:11434/api/generate"
DEFAULT_MODEL = "qwen2.5:14b"


@dataclass
class VacancyVerdict:
    verdict: str  # "APPROVED" | "REJECTED"
    summary: str
    reason: str
    technologies: list[str]
    salary: str
    match_score: int
    raw_response: str = ""

    @property
    def is_approved(self) -> bool:
        return self.verdict.upper() == "APPROVED" or self.match_score >= 50


class LLMClient:
    """Асинхронный клиент для работы с локальной моделью Qwen через Ollama."""

    def __init__(self, model: str = DEFAULT_MODEL, base_url: str = OLLAMA_API_URL):
        self.model = model
        self.base_url = base_url

    async def _call_ollama(self, prompt: str, system_prompt: str = "", temperature: float = 0.1) -> str:
        payload = {
            "model": self.model,
            "prompt": prompt,
            "system": system_prompt,
            "stream": False,
            "options": {
                "temperature": temperature,
                "top_p": 0.9,
            },
        }

        async with httpx.AsyncClient(timeout=90.0) as client:
            response = await client.post(self.base_url, json=payload)
            response.raise_for_status()
            data = response.json()
            return data.get("response", "").strip()

    async def evaluate_vacancy(
        self,
        *,
        title: str,
        text: str,
        source_url: str = "",
    ) -> VacancyVerdict:
        """Оценивает вакансию через Qwen и автоматически логирует вердикт в Excel."""
        criteria_context = memory_manager.get_prompt_context()

        system_prompt = f"""
Ты — персональный ИИ-ассистент и технический рекрутер для Senior Go / Python разработчика.
Твоя задача: беспристрастно и строго проанализировать текст вакансии и вынести вердикт: подходит ли вакансия кандидату с учётом его строгих требований («капризов»).

{criteria_context}

ПРАВИЛА ОЦЕНКИ И ШКАЛА БАЛЛОВ (match_score от 0 до 100):
ПОРОГ ПРОХОЖДЕНИЯ ВАКАНСИИ: match_score >= 50%!
1. APPROVED (балл 50-100%):
   - 75-100%: Идеально подходит соискателю (Remote, стек Go и/или Python, таймзона UTC+3, B2B контракт, оплата в валюте/крипте).
   - 50-74%: Хорошая релевантная вакансия! Есть Go или Python, удалённая работа, но есть сопутствующий стек (C++, Rust, TypeScript) или вилка обсуждается на интервью. Ставь вердикт "APPROVED"!
2. REJECTED (балл 0-49%):
   - Если требуется обязательное присутствие в офисе (On-site / Hybrid).
   - Если требуется гражданство только США/Канады/ЕС (US/EU only, US Citizen required).
   - Если основной стек НЕ Go и НЕ Python (например только Java, C#, PHP, Frontend, продажи, саппорт).
   - Если это вакансия для джуниоров / стажёров.

ОБЯЗАТЕЛЬНОЕ ПРАВИЛО ПЕРЕВОДА НА РУССКИЙ (В СКОБКАХ):
Все английские слова, названия должностей, ключевые технологии, термины и требования ты ОБЯЗАН сопровождать переводом на русский язык в круглых скобках!
Пример:
- "Senior Go Developer (Старший Go-разработчик)"
- "High Load & Microservices (Высокие нагрузки и микросервисы)"
- "Smart Contract Audit (Аудит смарт-контрактов)"
- "Full Remote (Полная удалёнка)"

ФОРМАТ ОТВЕТА:
Ты ОБЯЗАН ответить СТРОГО в формате валидного JSON без markdown обёрток и лишних слов:
{{
  "verdict": "APPROVED" или "REJECTED",
  "summary": "Краткое выжатое описание вакансии на русском языке (2-3 предложения: продукт, стек, ключевые задачи. Все английские термины сопровождать переводом на русский в скобках)",
  "reason": "Четкая и аргументированная причина вердикта (почему одобрено или по какому конкретно пункту отказ, с переводом терминов на русский в скобках)",
  "technologies": ["Go (Го)", "ClickHouse (КликХаус)", "PostgreSQL (Постгрес)"],
  "salary": "Зарплатная вилка с валютой (или 'Не указана')",
  "match_score": 85
}}
""".strip()

        user_prompt = f"""
Пожалуйста, оцени вакансию:
ЗАГОЛОВОК / ПОЗИЦИЯ: {title}
ИСТОЧНИК / ССЫЛКА: {source_url}
ТЕКСТ ВАКАНСИИ:
{text[:4000]}
""".strip()

        try:
            raw_output = await self._call_ollama(user_prompt, system_prompt=system_prompt)
            # Очистка JSON от возможных markdown тегов ```json ... ```
            cleaned_json = raw_output.strip()
            if cleaned_json.startswith("```"):
                lines = cleaned_json.split("\n")
                if lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].startswith("```"):
                    lines = lines[:-1]
                cleaned_json = "\n".join(lines).strip()

            data = json.loads(cleaned_json)

            verdict_str = str(data.get("verdict", "REJECTED")).upper()
            summary = str(data.get("summary", "Краткое описание отсутствует"))
            reason = str(data.get("reason", "Причина не указана"))
            techs = data.get("technologies", [])
            if isinstance(techs, list):
                techs_str = ", ".join(str(t) for t in techs)
            else:
                techs_str = str(techs)
            salary = str(data.get("salary", "Не указана"))
            score = int(data.get("match_score", 0 if verdict_str == "REJECTED" else 80))

            verdict_obj = VacancyVerdict(
                verdict=verdict_str,
                summary=summary,
                reason=reason,
                technologies=techs if isinstance(techs, list) else [techs_str],
                salary=salary,
                match_score=score,
                raw_response=raw_output,
            )

        except Exception as e:
            logger.error("LLM evaluation parsing failed: %s. Raw: %s", e, raw_output if "raw_output" in locals() else "")
            # Фоллбек при сбое парсинга
            verdict_obj = VacancyVerdict(
                verdict="REJECTED",
                summary="Не удалось структурировать ответ нейросети",
                reason=f"Ошибка парсинга LLM: {e}",
                technologies=[],
                salary="Не указана",
                match_score=0,
                raw_response=str(e),
            )

        # Автоматически пишем в Excel таблицу
        await excel_logger.log_verdict(
            status=verdict_obj.verdict,
            url=source_url,
            title=title,
            summary=verdict_obj.summary,
            reason=verdict_obj.reason,
            technologies=", ".join(verdict_obj.technologies),
            salary=verdict_obj.salary,
            match_score=verdict_obj.match_score,
        )

        return verdict_obj

    async def update_memory_from_user_message(self, user_text: str) -> str:
        """Интерпретирует текстовую команду пользователя («каприз») и обновляет agent_memory.json."""
        current_data = memory_manager.get_data()

        system_prompt = """
Ты — менеджер памяти ИИ-агента поиска вакансий.
Пользователь обращается к тебе с инструкцией по изменению критериев поиска («капризов») или персональных данных.

Твоя задача:
1. Понять, какие именно параметры нужно изменить (добавить/удалить технологии, изменить зарплатную вилку, правила, контакты).
2. Вернуть валидный JSON со списком действий.

ФОРМАТ ОТВЕТА (СТРОГО JSON):
{
  "explanation": "Краткий вежливый ответ пользователю на русском о том, что именно изменено и сохранено в памяти",
  "add_technologies": ["ClickHouse"],
  "remove_technologies": ["PHP"],
  "add_rules": ["Только контракты с оплатой в крипте"],
  "remove_rules": [],
  "min_salary_usd": 4000,
  "profile_updates": {
    "github": "https://github.com/..."
  }
}
Если какой-то ключ не меняется, не включай его или оставь пустым списком/null.
""".strip()

        prompt = f"""
ТЕКУЩИЕ ДАННЫЕ ПАМЯТИ:
{json.dumps(current_data, ensure_ascii=False, indent=2)}

СООБЩЕНИЕ ПОЛЬЗОВАТЕЛЯ:
"{user_text}"
""".strip()

        try:
            raw = await self._call_ollama(prompt, system_prompt=system_prompt, temperature=0.0)
            cleaned = raw.strip()
            if cleaned.startswith("```"):
                lines = cleaned.split("\n")
                if lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].startswith("```"):
                    lines = lines[:-1]
                cleaned = "\n".join(lines).strip()

            res = json.loads(cleaned)

            # Применяем изменения
            for tech in res.get("add_technologies", []):
                memory_manager.add_technology(tech)
            for tech in res.get("remove_technologies", []):
                memory_manager.remove_technology(tech)
            for rule in res.get("add_rules", []):
                memory_manager.update_rule(rule)
            for rule in res.get("remove_rules", []):
                memory_manager.remove_rule(rule)
            if res.get("min_salary_usd"):
                memory_manager.update_whims({"min_salary_usd": int(res["min_salary_usd"])})
            if res.get("profile_updates") and isinstance(res["profile_updates"], dict):
                facts = memory_manager.get_profile_facts()
                facts.update(res["profile_updates"])
                memory_manager._save_raw(memory_manager.get_data())

            return res.get("explanation", "✅ Память успешно обновлена!")

        except Exception as e:
            logger.error("Failed to process natural command via LLM: %s", e)
            return f"⚠️ Не удалось распознать команду: {e}"

    async def translate_form_question(self, question: str) -> str:
        """Переводит вопрос/название поля анкеты с английского на русский в скобках."""
        prompt = f"""
Переведи на русский язык вопрос или название поля из формы отклика на вакансию.
Оригинал: "{question}"

Формат ответа: строго строка вида:
Original English Question (Русский понятный перевод в скобках)
Без лишних кавычек и пояснений.
""".strip()
        try:
            translation = await self._call_ollama(prompt, temperature=0.0)
            return translation.strip()
        except Exception as e:
            logger.error("Failed to translate question '%s': %s", question, e)
            return f"{question} (Требуется ввести данные)"

    async def parse_resume(self, resume_text: str) -> dict[str, Any]:
        """Анализирует текст резюме с помощью Qwen и извлекает структурированные данные."""
        system_prompt = """
Ты — технический рекрутер и парсер резюме.
Проанализируй текст резюме кандидата и извлеки ключевые данные.
Все английские названия ролей и ключевых технологий снабди переводом на русский в скобках.

ФОРМАТ ОТВЕТА (СТРОГО JSON):
{
  "name": "Имя кандидата",
  "title": "Должность (Senior Go Developer (Старший Go-разработчик))",
  "experience_years": "Количество лет опыта (например: 5+ лет)",
  "technologies": ["Go (Го)", "Python (Пайтон)", "PostgreSQL"],
  "github": "URL профиля GitHub (или пустая строка)",
  "linkedin": "URL профиля LinkedIn (или пустая строка)",
  "email": "Email (или пустая строка)",
  "phone": "Телефон (или пустая строка)",
  "telegram": "Telegram ник (или пустая строка)",
  "summary": "Краткая выжимка опыта кандидата на русском языке (3-4 предложения)"
}
""".strip()
        try:
            raw = await self._call_ollama(resume_text[:4000], system_prompt=system_prompt, temperature=0.1)
            cleaned = raw.strip()
            if cleaned.startswith("```"):
                lines = cleaned.split("\n")
                if lines[0].startswith("```"):
                    lines = lines[1:]
                if lines and lines[-1].startswith("```"):
                    lines = lines[:-1]
                cleaned = "\n".join(lines).strip()
            return json.loads(cleaned)
        except Exception as e:
            logger.error("Failed to parse resume via LLM: %s", e)
            return {"summary": "Не удалось распарсить резюме автоматически", "error": str(e)}


llm_client = LLMClient()
