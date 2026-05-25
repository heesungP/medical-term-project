from __future__ import annotations

import asyncio
import logging
import os
import re
import tempfile
import uuid
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import selectinload
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import ContextTypes

from src.agents import ingredient_agent, ocr_agent
from src.bot import messages
from src.commands import render_help
from src.config import settings
from src.db.models import (
    DoseEvent,
    Ingredient,
    Prescription,
    SideEffectLog,
    User,
)
from src.db.session import get_session
from src.disclaimer import DISCLAIMER_LONG, with_disclaimer
from src.ocr.paddle_ocr import PaddleOcrEngine
from src.scheduler import jobs as scheduler_jobs

logger = logging.getLogger(__name__)

TZ = ZoneInfo(settings.timezone)

_drafts: dict[str, dict[str, Any]] = {}
_supplement_next_photo: set[int] = set()  # chat_ids whose next photo is supplement
SUPPLEMENT_DEFAULT_DAYS = 90


# -------------- Access guard --------------


def _is_allowed(update: Update) -> bool:
    allowed = settings.telegram_allowed_chat_id
    if allowed is None:
        return True
    chat = update.effective_chat
    return chat is not None and chat.id == allowed


async def _deny(update: Update) -> None:
    if update.effective_chat is None:
        return
    await update.effective_chat.send_message(
        "접근이 허용되지 않은 사용자입니다. TELEGRAM_ALLOWED_CHAT_ID 설정을 확인하세요."
    )


# -------------- User helpers --------------


async def _get_or_create_user(chat_id: int) -> User:
    async with get_session() as session:
        existing = (
            await session.execute(select(User).where(User.telegram_chat_id == chat_id))
        ).scalar_one_or_none()
        if existing is not None:
            return existing
        user = User(
            telegram_chat_id=chat_id,
            timezone=settings.timezone,
            breakfast_time=settings.default_breakfast,
            lunch_time=settings.default_lunch,
            dinner_time=settings.default_dinner,
            bedtime=settings.default_bedtime,
        )
        session.add(user)
        await session.flush()
        await session.refresh(user)
        scheduler_jobs.register_meal_jobs(user)
        scheduler_jobs.register_weekly_report(user)
        return user


# -------------- Command handlers --------------


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update):
        chat = update.effective_chat
        if chat:
            print(f"[ACCESS] new chat_id={chat.id}")
        return await _deny(update)
    chat = update.effective_chat
    if chat is None:
        return
    print(f"[ACCESS] /start from chat_id={chat.id}")
    user = await _get_or_create_user(chat.id)
    await chat.send_message(
        text=with_disclaimer(messages.welcome_text()),
        parse_mode="Markdown",
    )
    await chat.send_message(
        text=(
            f"현재 설정된 시간\n"
            f" 🍳 아침 {user.breakfast_time:%H:%M}\n"
            f" 🥗 점심 {user.lunch_time:%H:%M}\n"
            f" 🍚 저녁 {user.dinner_time:%H:%M}\n"
            f" 🌙 취침 {user.bedtime:%H:%M}\n\n"
            "변경: `/settime breakfast 07:30`  (meal 키: breakfast/lunch/dinner/bedtime)"
        ),
        parse_mode="Markdown",
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update):
        return await _deny(update)
    await update.effective_chat.send_message(render_help(), parse_mode="Markdown")


async def cmd_disclaimer(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update):
        return await _deny(update)
    await update.effective_chat.send_message(DISCLAIMER_LONG, parse_mode="Markdown")


async def cmd_settime(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update):
        return await _deny(update)
    chat = update.effective_chat
    args = context.args or []
    if len(args) != 2:
        return await chat.send_message(
            "사용법: `/settime <meal> <HH:MM>`\nmeal: breakfast/lunch/dinner/bedtime",
            parse_mode="Markdown",
        )
    meal, hhmm = args
    if meal not in {"breakfast", "lunch", "dinner", "bedtime"}:
        return await chat.send_message("meal은 breakfast/lunch/dinner/bedtime 중 하나여야 합니다.")
    try:
        hh, mm = hhmm.split(":")
        new_time = time(int(hh), int(mm))
    except Exception:
        return await chat.send_message("시간 형식은 HH:MM 입니다. 예) 07:30")

    async with get_session() as session:
        user = (
            await session.execute(
                select(User).where(User.telegram_chat_id == chat.id)
            )
        ).scalar_one_or_none()
        if user is None:
            return await chat.send_message("먼저 /start 를 실행해주세요.")
        setattr(user, f"{meal}_time" if meal != "bedtime" else "bedtime", new_time)
        await session.flush()
        scheduler_jobs.register_meal_jobs(user)
    await chat.send_message(f"✅ {meal} 시간이 {new_time:%H:%M} 로 저장되었습니다.")


async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update):
        return await _deny(update)
    chat = update.effective_chat
    async with get_session() as session:
        user = (
            await session.execute(
                select(User).where(User.telegram_chat_id == chat.id)
            )
        ).scalar_one_or_none()
        if user is None:
            return await chat.send_message("먼저 /start 를 실행해주세요.")
        rx = (
            await session.execute(
                select(Prescription)
                .options(selectinload(Prescription.ingredients))
                .where(
                    Prescription.user_id == user.id,
                    Prescription.status == "active",
                )
                .order_by(Prescription.start_date.desc())
            )
        ).scalars().all()
    await chat.send_message(messages.list_active_text(rx), parse_mode="Markdown")


async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update):
        return await _deny(update)
    chat = update.effective_chat
    now = datetime.now(TZ)
    today_start = datetime.combine(now.date(), time(0, 0))
    today_end = today_start + timedelta(days=1)
    async with get_session() as session:
        user = (
            await session.execute(
                select(User).where(User.telegram_chat_id == chat.id)
            )
        ).scalar_one_or_none()
        if user is None:
            return await chat.send_message("먼저 /start 를 실행해주세요.")
        events = (
            await session.execute(
                select(DoseEvent)
                .join(Prescription, Prescription.id == DoseEvent.prescription_id)
                .where(
                    Prescription.user_id == user.id,
                    DoseEvent.scheduled_at >= today_start,
                    DoseEvent.scheduled_at < today_end,
                )
                .order_by(DoseEvent.scheduled_at.asc())
            )
        ).scalars().all()
    await chat.send_message(
        messages.today_schedule_text(now, events), parse_mode="Markdown"
    )


async def cmd_history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update):
        return await _deny(update)
    await _send_history(update, context, year=None)


async def cmd_history_year(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update):
        return await _deny(update)
    args = context.args or []
    if len(args) != 1 or not args[0].isdigit():
        return await update.effective_chat.send_message(
            "사용법: `/history_year 2026`", parse_mode="Markdown"
        )
    await _send_history(update, context, year=int(args[0]))


async def _send_history(
    update: Update, context: ContextTypes.DEFAULT_TYPE, year: int | None
) -> None:
    chat = update.effective_chat
    async with get_session() as session:
        user = (
            await session.execute(
                select(User).where(User.telegram_chat_id == chat.id)
            )
        ).scalar_one_or_none()
        if user is None:
            return await chat.send_message("먼저 /start 를 실행해주세요.")
        stmt = (
            select(Prescription)
            .options(selectinload(Prescription.ingredients))
            .where(Prescription.user_id == user.id)
            .order_by(Prescription.start_date.desc())
        )
        if year is not None:
            y_start = date(year, 1, 1)
            y_end = date(year + 1, 1, 1)
            stmt = stmt.where(
                Prescription.start_date >= y_start,
                Prescription.start_date < y_end,
            )
        stmt = stmt.limit(10 if year is None else 50)
        prescriptions = (await session.execute(stmt)).scalars().all()

        stats_by_rx: dict[int, dict[str, int]] = {}
        side_effects_by_rx: dict[int, list[SideEffectLog]] = {}
        for p in prescriptions:
            counts = {"total": 0, "taken": 0}
            events = (
                await session.execute(
                    select(DoseEvent).where(DoseEvent.prescription_id == p.id)
                )
            ).scalars().all()
            counts["total"] = len(events)
            counts["taken"] = sum(1 for e in events if e.status == "taken")
            stats_by_rx[p.id] = counts

            ses = (
                await session.execute(
                    select(SideEffectLog).where(SideEffectLog.prescription_id == p.id)
                )
            ).scalars().all()
            side_effects_by_rx[p.id] = list(ses)

    title = "처방 이력" if year is None else f"{year}년 처방 이력"
    await chat.send_message(
        messages.history_text(prescriptions, stats_by_rx, side_effects_by_rx, title),
        parse_mode="Markdown",
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update):
        return await _deny(update)
    chat = update.effective_chat
    args = context.args or []
    if len(args) != 1 or not args[0].isdigit():
        return await chat.send_message(
            "사용법: `/cancel <처방_id>` (예: `/cancel 3`)", parse_mode="Markdown"
        )
    rx_id = int(args[0])
    async with get_session() as session:
        user = (
            await session.execute(
                select(User).where(User.telegram_chat_id == chat.id)
            )
        ).scalar_one_or_none()
        prescription = await session.get(Prescription, rx_id)
        if prescription is None or user is None or prescription.user_id != user.id:
            return await chat.send_message("해당 처방을 찾을 수 없습니다.")
        prescription.status = "cancelled"
        kind = getattr(prescription, "kind", "drug")
    await scheduler_jobs.cancel_prescription_jobs(rx_id)
    label = "영양제" if kind == "supplement" else "처방"
    await chat.send_message(f"✅ {label} #{rx_id} 취소 완료.")


async def cmd_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update):
        return await _deny(update)
    chat = update.effective_chat
    async with get_session() as session:
        user = (
            await session.execute(
                select(User).where(User.telegram_chat_id == chat.id)
            )
        ).scalar_one_or_none()
        if user is None:
            return await chat.send_message("먼저 /start 를 실행해주세요.")
    text = await build_weekly_report(user.id)
    await chat.send_message(with_disclaimer(text), parse_mode="Markdown")


async def build_weekly_report(user_id: int) -> str:
    now = datetime.now(TZ)
    since = now - timedelta(days=7)
    async with get_session() as session:
        events = (
            await session.execute(
                select(DoseEvent)
                .join(Prescription, Prescription.id == DoseEvent.prescription_id)
                .where(
                    Prescription.user_id == user_id,
                    DoseEvent.scheduled_at >= since.replace(tzinfo=None),
                    DoseEvent.scheduled_at <= now.replace(tzinfo=None),
                )
            )
        ).scalars().all()
        ses = (
            await session.execute(
                select(SideEffectLog).where(
                    SideEffectLog.user_id == user_id,
                    SideEffectLog.noted_at >= since.replace(tzinfo=None),
                )
            )
        ).scalars().all()
        active = (
            await session.execute(
                select(Prescription).where(
                    Prescription.user_id == user_id,
                    Prescription.status == "active",
                )
            )
        ).scalars().all()

    total = len(events)
    taken = sum(1 for e in events if e.status == "taken")
    missed = sum(1 for e in events if e.status == "missed")

    counts: dict[str, int] = {}
    for s in ses:
        counts[s.symptom] = counts.get(s.symptom, 0) + 1
    top = sorted(counts.items(), key=lambda kv: kv[1], reverse=True)[:3]

    return messages.weekly_report_text(total, taken, missed, top, len(active))


async def cmd_supplement(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """다음에 보내는 사진을 영양제 라벨로 처리하거나, 텍스트로 즉시 등록."""
    if not _is_allowed(update):
        return await _deny(update)
    chat = update.effective_chat
    args = context.args or []

    if args and args[0] == "add" and len(args) >= 2:
        name, dose, daily_amount = _parse_supplement_add_args(args[1:])
        if not name:
            return await chat.send_message(
                "사용법: `/supplement add <성분명> [1정함량] [1일권장량]`\n"
                "예: `/supplement add 비타민D 1000IU` 또는 `/supplement add 마그네슘 200mg 400mg`",
                parse_mode="Markdown",
            )
        await _register_supplement_by_name(update, context, name, dose, daily_amount)
        return

    _supplement_next_photo.add(chat.id)
    await chat.send_message(
        "🥗 *영양제 등록 모드* — 다음에 보내는 사진을 영양제 라벨로 처리합니다.\n"
        "취소하려면 그냥 다른 명령을 사용하거나 사진을 보내지 마세요.\n"
        "성분명을 직접 입력해 등록하려면: `/supplement add <성분명> [1정함량] [1일권장량]`",
        parse_mode="Markdown",
    )


_DOSE_TOKEN_RE = re.compile(r"^[\d.,]+\s*(mg|mcg|µg|ug|g|iu|ml|정|캡슐|포|%)$", re.IGNORECASE)


def _parse_supplement_add_args(tokens: list[str]) -> tuple[str, str | None, str | None]:
    """뒤쪽 토큰이 함량 패턴이면 dose / daily_amount 로 분리.

    예) ["비타민D", "1000IU"]            -> ("비타민D", "1000IU", None)
       ["마그네슘", "200mg", "400mg"]    -> ("마그네슘", "200mg", "400mg")
       ["오메가-3", "1000mg", "EPA+DHA"] -> ("오메가-3 1000mg EPA+DHA", None, None)
         (마지막 토큰이 함량 아니면 전체를 name 으로)
    """
    dose: str | None = None
    daily_amount: str | None = None
    working = list(tokens)
    if working and _DOSE_TOKEN_RE.match(working[-1].strip()):
        last = working.pop()
        if working and _DOSE_TOKEN_RE.match(working[-1].strip()):
            dose = working.pop()
            daily_amount = last
        else:
            dose = last
    name = " ".join(working).strip()
    return name, dose, daily_amount


async def _register_supplement_by_name(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    name: str,
    dose: str | None = None,
    daily_amount: str | None = None,
) -> None:
    chat = update.effective_chat
    user = await _get_or_create_user(chat.id)
    await chat.send_action(ChatAction.TYPING)
    label_parts = [name]
    if dose:
        label_parts.append(dose)
    if daily_amount and daily_amount != dose:
        label_parts.append(f"1일 {daily_amount}")
    await chat.send_message(
        f"🔎 *{' · '.join(label_parts)}* 영양제 정보 정리 중...", parse_mode="Markdown"
    )

    seed_ingredient = {
        "name": name,
        "raw": name,
        "dose": dose,
        "daily_amount": daily_amount,
    }
    enriched = await ingredient_agent.enrich([seed_ingredient], kind="supplement")
    # 텍스트 등록은 사용자 입력이 진실이므로 LLM이 덮어쓰지 못하게 강제 주입
    if enriched:
        enriched[0].dose = dose or enriched[0].dose
        enriched[0].daily_amount = daily_amount or enriched[0].daily_amount

    parsed_stub = ocr_agent.ParsedPrescription(
        pharmacy=None,
        prescribed_date=None,
        days=None,
        doses_per_day=None,
        meal_relation=None,
        time_slots=[],
        ingredients=[seed_ingredient],
        raw_json={
            "manual_supplement": True,
            "name": name,
            "dose": dose,
            "daily_amount": daily_amount,
        },
    )

    draft_key = uuid.uuid4().hex[:10]
    _drafts[draft_key] = {
        "user_id": user.id,
        "parsed": parsed_stub,
        "enriched": enriched,
        "image_file_id": None,
        "kind": "supplement",
        "created_at": datetime.now(TZ),
    }

    summary = messages.render_prescription_summary(
        parsed_days=None,
        parsed_time_slots=[],
        parsed_meal_relation=None,
        ingredients=enriched,
        pharmacy=None,
        kind="supplement",
    )
    await chat.send_message(
        with_disclaimer(summary),
        parse_mode="Markdown",
        reply_markup=messages.prescription_confirm_keyboard(draft_key),
    )


async def cmd_sideeffect(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update):
        return await _deny(update)
    chat = update.effective_chat
    await chat.send_message(
        with_disclaimer("🩺 최근 복용 약과 관련해 어떤 증상이 있었나요?"),
        parse_mode="Markdown",
        reply_markup=messages.side_effect_symptom_keyboard(dose_event_id=0),
    )


# -------------- Photo handler --------------


OCR_TIMEOUT_SEC = 90
LLM_TIMEOUT_SEC = 60


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update):
        return await _deny(update)
    chat = update.effective_chat
    if chat is None or update.message is None or not update.message.photo:
        return
    logger.info("on_photo: start chat_id=%s", chat.id)
    user = await _get_or_create_user(chat.id)
    kind = "supplement" if chat.id in _supplement_next_photo else "drug"
    _supplement_next_photo.discard(chat.id)

    await chat.send_action(ChatAction.TYPING)
    intro = "🥗 영양제 라벨 OCR 분석 중..." if kind == "supplement" else "📷 OCR 분석 중... 잠시만 기다려 주세요."
    await chat.send_message(intro)

    photo = update.message.photo[-1]
    logger.info("on_photo: downloading photo file_id=%s size=%sx%s", photo.file_id, photo.width, photo.height)
    file = await photo.get_file()
    tmp_dir = tempfile.gettempdir()
    local_path = os.path.join(tmp_dir, f"rx_{uuid.uuid4().hex}.jpg")
    await file.download_to_drive(local_path)
    logger.info("on_photo: photo saved to %s (%d bytes)", local_path, os.path.getsize(local_path))

    try:
        logger.info("on_photo: acquiring PaddleOcrEngine instance")
        engine = PaddleOcrEngine.instance()
        logger.info("on_photo: running OCR (timeout=%ds)", OCR_TIMEOUT_SEC)
        try:
            ocr_result = await asyncio.wait_for(
                engine.extract(local_path), timeout=OCR_TIMEOUT_SEC
            )
        except asyncio.TimeoutError:
            logger.error("OCR timed out after %ds for %s", OCR_TIMEOUT_SEC, local_path)
            return await chat.send_message(
                f"⏱ OCR이 {OCR_TIMEOUT_SEC}초 안에 끝나지 않았어요. "
                "더 작은 사진이나 더 또렷한 사진으로 다시 시도해주세요."
            )
        logger.info(
            "on_photo: OCR ok lines=%d min_conf=%.2f avg_conf=%.2f",
            len(ocr_result.lines), ocr_result.min_confidence, ocr_result.avg_confidence,
        )
        if not ocr_result.lines:
            return await chat.send_message(
                "🙈 글자를 읽지 못했어요. 조명을 밝게 하고 다시 찍어주세요."
            )
        if ocr_result.min_confidence < settings.paddle_ocr_min_confidence:
            logger.info(
                "low confidence: min=%.2f avg=%.2f",
                ocr_result.min_confidence,
                ocr_result.avg_confidence,
            )
            await chat.send_message(
                "🔎 일부 글자가 흐릿해요. 가능한 또렷하게 다시 찍어주세요. "
                "계속 진행은 합니다..."
            )

        logger.info("on_photo: calling ocr_agent.structure (timeout=%ds)", LLM_TIMEOUT_SEC)
        try:
            parsed = await asyncio.wait_for(
                ocr_agent.structure(ocr_result.joined_text, kind=kind),
                timeout=LLM_TIMEOUT_SEC,
            )
        except asyncio.TimeoutError:
            logger.error("ocr_agent.structure timed out")
            return await chat.send_message("⏱ LLM 구조화가 너무 오래 걸렸어요. 다시 시도해주세요.")
        logger.info("on_photo: parsed ingredients=%d", len(parsed.ingredients))
        if not parsed.ingredients:
            return await chat.send_message(
                "성분을 추출하지 못했습니다. 성분이 적힌 부분이 잘 보이는 사진으로 다시 보내주세요."
            )
        logger.info("on_photo: calling ingredient_agent.enrich (timeout=%ds)", LLM_TIMEOUT_SEC)
        try:
            enriched = await asyncio.wait_for(
                ingredient_agent.enrich(parsed.ingredients, kind=kind),
                timeout=LLM_TIMEOUT_SEC,
            )
        except asyncio.TimeoutError:
            logger.error("ingredient_agent.enrich timed out")
            return await chat.send_message("⏱ 성분 정보 정리가 너무 오래 걸렸어요. 다시 시도해주세요.")
        logger.info("on_photo: enriched %d ingredient(s)", len(enriched))
    finally:
        try:
            os.remove(local_path)
        except OSError:
            pass

    draft_key = uuid.uuid4().hex[:10]
    _drafts[draft_key] = {
        "user_id": user.id,
        "parsed": parsed,
        "enriched": enriched,
        "image_file_id": photo.file_id,
        "kind": kind,
        "created_at": datetime.now(TZ),
    }

    summary = messages.render_prescription_summary(
        parsed_days=parsed.days,
        parsed_time_slots=parsed.time_slots,
        parsed_meal_relation=parsed.meal_relation,
        ingredients=enriched,
        pharmacy=parsed.pharmacy,
        kind=kind,
    )
    await chat.send_message(
        with_disclaimer(summary),
        parse_mode="Markdown",
        reply_markup=messages.prescription_confirm_keyboard(draft_key),
    )


# -------------- Callback handlers --------------


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _is_allowed(update):
        return
    query = update.callback_query
    if query is None or query.data is None:
        return
    data = query.data
    await query.answer()
    parts = data.split(":")
    ns = parts[0]
    if ns == "px":
        await _handle_px_callback(update, context, parts)
    elif ns == "dose":
        await _handle_dose_callback(update, context, parts)
    elif ns == "se":
        await _handle_se_callback(update, context, parts)


async def _handle_px_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE, parts: list[str]
) -> None:
    _, action, draft_key = parts[0], parts[1], parts[2]
    query = update.callback_query
    draft = _drafts.pop(draft_key, None)
    if draft is None:
        await query.edit_message_text("⌛ 초안이 만료되었습니다. 사진을 다시 보내주세요.")
        return
    if action == "cancel":
        await query.edit_message_text("❌ 등록 취소했습니다.")
        return
    if action != "register":
        return
    parsed = draft["parsed"]
    enriched = draft["enriched"]
    kind = draft.get("kind", "drug")

    today = date.today()
    start_date = today
    default_days = SUPPLEMENT_DEFAULT_DAYS if kind == "supplement" else 3
    days = parsed.days or default_days
    end_date = start_date + timedelta(days=days - 1)

    async with get_session() as session:
        user = await session.get(User, draft["user_id"])
        prescription = Prescription(
            user_id=user.id,
            image_file_id=draft["image_file_id"],
            parsed_raw_json=parsed.raw_json,
            pharmacy_name=parsed.pharmacy,
            prescribed_date=_parse_date(parsed.prescribed_date),
            days=days,
            start_date=start_date,
            end_date=end_date,
            status="active",
            kind=kind,
        )
        session.add(prescription)
        await session.flush()

        for ing in enriched:
            slots = ing.dose_slots or parsed.time_slots
            session.add(
                Ingredient(
                    prescription_id=prescription.id,
                    name=ing.name,
                    dose=ing.dose,
                    daily_amount=ing.daily_amount,
                    purpose=ing.purpose,
                    precautions=ing.precautions,
                    food_interactions_json=ing.food_interactions,
                    mfds_item_seq=ing.mfds_item_seq,
                    source=ing.source,
                    times_per_day=(parsed.doses_per_day or len(slots) or 3),
                    meal_relation=(ing.meal_relation or parsed.meal_relation),
                    dose_slots_json=slots,
                )
            )
        await session.flush()

        prescription_full = (
            await session.execute(
                select(Prescription)
                .options(selectinload(Prescription.ingredients))
                .where(Prescription.id == prescription.id)
            )
        ).scalar_one()

    await scheduler_jobs.schedule_prescription(prescription_full, user)

    if kind == "supplement":
        await query.edit_message_text(
            f"✅ 영양제 #{prescription_full.id} 등록 완료 — "
            f"{start_date:%m/%d} 부터 (지속 섭취, 종료 알림 없음)"
        )
    else:
        await query.edit_message_text(
            f"✅ 처방 #{prescription_full.id} 등록 완료 — "
            f"{start_date:%m/%d}~{end_date:%m/%d} ({days}일)"
        )


async def _handle_dose_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE, parts: list[str]
) -> None:
    _, action, event_id_str = parts
    event_id = int(event_id_str)
    query = update.callback_query

    async with get_session() as session:
        event = await session.get(DoseEvent, event_id)
        if event is None:
            await query.edit_message_text("이미 처리된 알람입니다.")
            return

        if action == "taken":
            event.status = "taken"
            event.responded_at = datetime.now(TZ).replace(tzinfo=None)
        elif action == "skip":
            event.status = "missed"
            event.responded_at = datetime.now(TZ).replace(tzinfo=None)
        elif action == "snooze":
            snooze_at = datetime.now(TZ) + timedelta(minutes=30)
            event.status = "pending"
            event.scheduled_at = snooze_at.replace(tzinfo=None)
            scheduler_jobs._add_dose_job(
                scheduler_jobs.get_scheduler(),
                event.id,
                snooze_at,
                slot="",
            )

    try:
        scheduler_jobs.get_scheduler().remove_job(f"dose-fu:{event_id}")
    except Exception:
        pass

    if action == "taken":
        await scheduler_jobs.schedule_side_effect_checkin(event_id)
        await query.edit_message_text("✅ 복약 확인. 1시간 후 이상증상 체크해드릴게요.")
    elif action == "skip":
        await query.edit_message_text("⏭ 복약 건너뜀으로 기록했습니다.")
    elif action == "snooze":
        await query.edit_message_text("⏱ 30분 뒤에 다시 알려드릴게요.")


async def _handle_se_callback(
    update: Update, context: ContextTypes.DEFAULT_TYPE, parts: list[str]
) -> None:
    query = update.callback_query
    kind = parts[1]

    if kind == "sym":
        _, _, event_id_str, symptom = parts
        event_id = int(event_id_str)
        if symptom == "없음":
            await query.edit_message_text("🙆 부작용 없음으로 기록했습니다.")
            return

        async with get_session() as session:
            prescription_id = None
            user_id = None
            if event_id > 0:
                event = await session.get(DoseEvent, event_id)
                if event is not None:
                    prescription_id = event.prescription_id
                    prescription = await session.get(Prescription, prescription_id)
                    user_id = prescription.user_id if prescription else None
            if user_id is None:
                chat = update.effective_chat
                user = (
                    await session.execute(
                        select(User).where(User.telegram_chat_id == chat.id)
                    )
                ).scalar_one_or_none()
                user_id = user.id if user else None
            if user_id is None:
                await query.edit_message_text("사용자 정보를 찾을 수 없어 기록에 실패했습니다.")
                return
            log = SideEffectLog(
                user_id=user_id,
                prescription_id=prescription_id,
                symptom=symptom,
                severity="mild",
            )
            session.add(log)
            await session.flush()
            log_id = log.id
        await query.edit_message_text(
            f"📝 *{symptom}* 기록됨. 강도는 어느 정도였나요?",
            parse_mode="Markdown",
            reply_markup=messages.side_effect_severity_keyboard(log_id),
        )
        return

    if kind == "sev":
        _, _, log_id_str, severity = parts
        log_id = int(log_id_str)
        async with get_session() as session:
            log = await session.get(SideEffectLog, log_id)
            if log is not None:
                log.severity = severity
        await query.edit_message_text(f"✅ 강도 *{severity}* 로 저장했습니다.", parse_mode="Markdown")


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


# -------------- Exports --------------

__all__ = [
    "cmd_start",
    "cmd_help",
    "cmd_disclaimer",
    "cmd_settime",
    "cmd_list",
    "cmd_today",
    "cmd_history",
    "cmd_history_year",
    "cmd_cancel",
    "cmd_report",
    "cmd_sideeffect",
    "cmd_supplement",
    "on_photo",
    "on_callback",
    "build_weekly_report",
]
