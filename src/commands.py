"""Single source of truth for Telegram bot commands.

Used both for the /help response and the setMyCommands payload, so the two
cannot drift out of sync.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BotCommand:
    name: str
    description: str


COMMANDS: list[BotCommand] = [
    BotCommand("start", "초기 설정 + 면책 고지 안내"),
    BotCommand("help", "사용 가능한 커맨드 목록"),
    BotCommand("settime", "식사/취침 시간 설정"),
    BotCommand("list", "현재 활성 처방/영양제 목록"),
    BotCommand("today", "오늘 남은 복약 스케줄"),
    BotCommand("history", "처방 이력 타임라인 (최근 10건)"),
    BotCommand("history_year", "특정 연도 처방만 필터 (/history_year 2026)"),
    BotCommand("cancel", "처방/영양제 취소 (/cancel <id>)"),
    BotCommand("report", "주간 리포트 (복약률 + 부작용)"),
    BotCommand("sideeffect", "부작용 수동 기록"),
    BotCommand("supplement", "영양제 등록 (사진 또는 /supplement add <성분명>)"),
    BotCommand("disclaimer", "면책 고지 다시 보기"),
]


def render_help() -> str:
    lines = ["📋 *사용 가능한 커맨드*", ""]
    for cmd in COMMANDS:
        lines.append(f"/{cmd.name} — {cmd.description}")
    return "\n".join(lines)
