from __future__ import annotations

from datetime import time
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _parse_time(value: str | time) -> time:
    if isinstance(value, time):
        return value
    hh, mm = value.strip().split(":")
    return time(int(hh), int(mm))


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    openai_api_key: str
    openai_model: str = "gpt-4o-mini"

    telegram_bot_token: str
    telegram_allowed_chat_id: int | None = None

    public_data_api_key: str | None = None

    timezone: str = "Asia/Seoul"
    default_breakfast: time = Field(default=time(8, 0))
    default_lunch: time = Field(default=time(12, 30))
    default_dinner: time = Field(default=time(18, 30))
    default_bedtime: time = Field(default=time(22, 30))

    database_url: str = "sqlite+aiosqlite:///./data/medicine.db"
    log_level: str = "INFO"

    paddle_ocr_lang: str = "korean"
    paddle_ocr_use_gpu: bool = False
    paddle_ocr_min_confidence: float = 0.6
    paddleocr_home: Path = Path("./data/.paddleocr")

    @field_validator(
        "default_breakfast",
        "default_lunch",
        "default_dinner",
        "default_bedtime",
        mode="before",
    )
    @classmethod
    def _coerce_time(cls, v: str | time) -> time:
        return _parse_time(v)

    @field_validator("telegram_allowed_chat_id", mode="before")
    @classmethod
    def _coerce_chat_id(cls, v: str | int | None) -> int | None:
        if v is None or v == "" or (isinstance(v, str) and not v.strip()):
            return None
        return int(v)


settings = Settings()
