# AI Job Aggregator (Qwen + Telethon + aiogram)

An asynchronous job and freelance lead aggregator that monitors Telegram channels and job boards in real time, deduplicates incoming posts, evaluates relevance using a local **Qwen LLM**, and delivers structured alerts via a Telegram bot.

## Architecture & Pipeline

```text
┌───────────────────┐     ┌──────────────────────┐     ┌────────────────────┐
│ Telegram Channels │────▶│  Telethon Listener   │────▶│   Deduplication    │
│   & Job Boards    │     │  (Async Ingestion)   │     │ (Hash / DB Check)  │
└───────────────────┘     └──────────────────────┘     └─────────┬──────────┘
                                                                 │
┌───────────────────┐     ┌──────────────────────┐               ▼
│  User Telegram    │◀────│   aiogram 3 Bot      │◀────┌────────────────────┐
│  (Filtered Leads) │     │ (Alerts & Controls)  │     │  Local Qwen LLM    │
└───────────────────┘     └──────────────────────┘     │ (Scoring & Filter) │
                                                       └────────────────────┘
