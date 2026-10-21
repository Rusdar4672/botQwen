import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

logger = logging.getLogger(__name__)

EXCEL_FILE_PATH = Path(__file__).resolve().parent.parent / "data" / "llm_audit_log.xlsx"

# Цветовая палитра оформления таблицы
NAVY_HEADER_FILL = PatternFill(start_color="1B365D", end_color="1B365D", fill_type="solid")
HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")

APPROVED_FILL = PatternFill(start_color="E2EFDA", end_color="E2EFDA", fill_type="solid")
APPROVED_FONT = Font(name="Calibri", size=10, bold=True, color="276A3C")

REJECTED_FILL = PatternFill(start_color="FCE4D6", end_color="FCE4D6", fill_type="solid")
REJECTED_FONT = Font(name="Calibri", size=10, bold=True, color="C00000")

REGULAR_FONT = Font(name="Calibri", size=10)
LINK_FONT = Font(name="Calibri", size=10, color="0563C1", underline="single")

THIN_BORDER_SIDE = Side(border_style="thin", color="D9D9D9")
CELL_BORDER = Border(
    left=THIN_BORDER_SIDE,
    right=THIN_BORDER_SIDE,
    top=THIN_BORDER_SIDE,
    bottom=THIN_BORDER_SIDE,
)

COLUMNS = [
    ("ID", 8),
    ("Дата / Время", 18),
    ("Статус", 16),
    ("Ссылка на вакансию", 22),
    ("Позиция и Компания", 30),
    ("Краткое описание (TL;DR от Qwen)", 48),
    ("Причина вердикта (Аудит Qwen)", 48),
    ("Стек технологий", 24),
    ("Вилка / Валюта", 18),
    ("Балл (%)", 10),
]


class ExcelAuditLogger:
    """Сервис логирования вердиктов LLM в Excel-таблицу с автоформатированием."""

    def __init__(self, file_path: Path = EXCEL_FILE_PATH):
        self.file_path = file_path
        self._lock = asyncio.Lock()
        self._ensure_workbook_exists()

    def _ensure_workbook_exists(self) -> None:
        if self.file_path.exists():
            return

        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "LLM_Audit_Log"

        # Заголовок
        ws.row_dimensions[1].height = 28
        ws.freeze_panes = "A2"

        for col_idx, (col_name, width) in enumerate(COLUMNS, start=1):
            cell = ws.cell(row=1, column=col_idx, value=col_name)
            cell.fill = NAVY_HEADER_FILL
            cell.font = HEADER_FONT
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = CELL_BORDER
            col_letter = get_column_letter(col_idx)
            ws.column_dimensions[col_letter].width = width

        wb.save(self.file_path)
        logger.info("Initialized new Excel audit workbook at %s", self.file_path)

    def _write_row_sync(
        self,
        *,
        status: str,
        url: str,
        title: str,
        summary: str,
        reason: str,
        technologies: str,
        salary: str,
        match_score: int,
    ) -> int:
        self._ensure_workbook_exists()
        wb = openpyxl.load_workbook(self.file_path)
        ws = wb["LLM_Audit_Log"] if "LLM_Audit_Log" in wb.sheetnames else wb.active

        next_row = ws.max_row + 1
        record_id = next_row - 1

        now_str = datetime.now().strftime("%d.%m.%Y %H:%M")
        is_approved = "ОДОБР" in status.upper() or "APPROV" in status.upper() or match_score >= 50
        if is_approved and match_score >= 70:
            status_text = "✅ ОДОБРЕНО"
        elif match_score >= 50 or is_approved:
            status_text = "⚡ ПОДХОДИТ (≥50%)"
        else:
            status_text = "❌ ОТКЛОНЕНО"

        ws.row_dimensions[next_row].height = 36

        # ID
        c1 = ws.cell(row=next_row, column=1, value=record_id)
        c1.alignment = Alignment(horizontal="center", vertical="center")

        # Дата
        c2 = ws.cell(row=next_row, column=2, value=now_str)
        c2.alignment = Alignment(horizontal="center", vertical="center")

        # Статус
        c3 = ws.cell(row=next_row, column=3, value=status_text)
        c3.alignment = Alignment(horizontal="center", vertical="center")
        c3.fill = APPROVED_FILL if is_approved else REJECTED_FILL
        c3.font = APPROVED_FONT if is_approved else REJECTED_FONT

        # Ссылка
        c4 = ws.cell(row=next_row, column=4, value=url or "-")
        if url and (url.startswith("http://") or url.startswith("https://")):
            c4.hyperlink = url
            c4.font = LINK_FONT
        c4.alignment = Alignment(horizontal="left", vertical="center")

        # Позиция
        c5 = ws.cell(row=next_row, column=5, value=title or "Без названия")
        c5.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

        # Краткое описание
        c6 = ws.cell(row=next_row, column=6, value=summary or "-")
        c6.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

        # Причина
        c7 = ws.cell(row=next_row, column=7, value=reason or "-")
        c7.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

        # Стек
        c8 = ws.cell(row=next_row, column=8, value=technologies or "-")
        c8.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)

        # Вилка
        c9 = ws.cell(row=next_row, column=9, value=salary or "-")
        c9.alignment = Alignment(horizontal="center", vertical="center")

        # Балл
        c10 = ws.cell(row=next_row, column=10, value=f"{match_score}%")
        c10.alignment = Alignment(horizontal="center", vertical="center")

        # Общие границы и шрифт для нестилизованных ячеек
        for col_idx in range(1, 11):
            cell = ws.cell(row=next_row, column=col_idx)
            cell.border = CELL_BORDER
            if col_idx not in (3, 4):  # Статус и ссылка имеют свои шрифты
                cell.font = REGULAR_FONT

        wb.save(self.file_path)
        return record_id

    async def log_verdict(
        self,
        *,
        status: str,
        url: str,
        title: str,
        summary: str,
        reason: str,
        technologies: str = "",
        salary: str = "",
        match_score: int = 0,
    ) -> int:
        """Асинхронно записывает строку вердикта в Excel без блокировки Event Loop."""
        async with self._lock:
            try:
                record_id = await asyncio.to_thread(
                    self._write_row_sync,
                    status=status,
                    url=url,
                    title=title,
                    summary=summary,
                    reason=reason,
                    technologies=technologies,
                    salary=salary,
                    match_score=match_score,
                )
                logger.info("Audit logged row #%s: %s | %s", record_id, status, title[:30])
                return record_id
            except Exception as e:
                logger.error("Failed to write to Excel audit log: %s", e)
                return -1

    def get_stats_sync(self) -> dict[str, Any]:
        """Возвращает общую статистику из таблицы."""
        self._ensure_workbook_exists()
        try:
            wb = openpyxl.load_workbook(self.file_path, read_only=True)
            ws = wb["LLM_Audit_Log"] if "LLM_Audit_Log" in wb.sheetnames else wb.active

            total = 0
            approved = 0
            rejected = 0

            for row in ws.iter_rows(min_row=2, values_only=True):
                if not row or not any(row):
                    continue
                total += 1
                status_val = str(row[2]) if len(row) > 2 and row[2] else ""
                if "ОДОБР" in status_val or "APPROV" in status_val or "ПОДХОДИТ" in status_val:
                    approved += 1
                else:
                    rejected += 1

            wb.close()
            return {
                "total": total,
                "approved": approved,
                "rejected": rejected,
                "file_path": str(self.file_path),
                "file_size_kb": round(self.file_path.stat().st_size / 1024, 1),
            }
        except Exception as e:
            logger.error("Failed to read audit stats: %s", e)
            return {"total": 0, "approved": 0, "rejected": 0, "error": str(e)}

    async def get_stats(self) -> dict[str, Any]:
        return await asyncio.to_thread(self.get_stats_sync)


excel_logger = ExcelAuditLogger()
