from __future__ import annotations

import logging
from datetime import datetime, time, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from sqlalchemy import select

from src.bot import messages
from src.config import settings
from src.db.models import (
    DoseEvent,
    Ingredient,
    MealWarningCache,
    Prescription,
    User,
)
from src.db.session import get_session
from src.disclaimer import with_disclaimer
from src.scheduler.registry import get_scheduler

if TYPE_CHECKING:
    from telegram.ext import Application

logger = logging.getLogger(__name__)

TZ = ZoneInfo(settings.timezone)

_app: "Application | None" = None


def set_application(app: "Application") -> None:
    global _app
    _app = app


def _bot():
    if _app is None:
        raise RuntimeError("Application not set — call set_application() first")
    return _app.bot


SLOT_KEYS = ("breakfast", "lunch", "dinner", "bedtime")


def slot_to_time(user: User, slot: str) -> time:
    return {
        "breakfast": user.breakfast_time,
        "lunch": user.lunch_time,
        "dinner": user.dinner_time,
        "bedtime": user.bedtime,
    }[slot]


def job_id_dose(event_id: int) -> str:
    return f"dose:{event_id}"


def job_id_meal(user_id: int, slot: str) -> str:
    return f"meal:{user_id}:{slot}"


def job_id_end(prescription_id: int, label: str) -> str:
    return f"end:{prescription_id}:{label}"


def job_id_weekly(user_id: int) -> str:
    return f"weekly:{user_id}"


async def schedule_prescription(prescription: Prescription, user: User) -> None:
    """Create DoseEvent rows + register dose/end/meal jobs for a prescription."""
    scheduler = get_scheduler()

    async with get_session() as session:
        slots_by_ing = [ing.dose_slots_json or [] for ing in prescription.ingredients]
        union_slots = sorted(
            {slot for slots in slots_by_ing for slot in slots if slot in SLOT_KEYS},
            key=lambda s: SLOT_KEYS.index(s),
        )
        if not union_slots:
            union_slots = ["breakfast", "lunch", "dinner"][: (prescription.ingredients[0].times_per_day or 3)]

        now = datetime.now(TZ)
        for day_offset in range(prescription.days):
            day = prescription.start_date + timedelta(days=day_offset)
            for slot in union_slots:
                slot_time = slot_to_time(user, slot)
                scheduled_at = datetime.combine(day, slot_time, tzinfo=TZ)
                if scheduled_at < now - timedelta(minutes=1):
                    continue
                event = DoseEvent(
                    prescription_id=prescription.id,
                    scheduled_at=scheduled_at.replace(tzinfo=None),
                    status="pending",
                )
                session.add(event)
                await session.flush()
                _add_dose_job(scheduler, event.id, scheduled_at, slot)

    _add_end_jobs(scheduler, prescription)


def _add_dose_job(scheduler, event_id: int, when: datetime, slot: str) -> None:
    scheduler.add_job(
        fire_dose_reminder,
        trigger=DateTrigger(run_date=when),
        args=[event_id, slot],
        id=job_id_dose(event_id),
        replace_existing=True,
        misfire_grace_time=300,
    )


def _add_end_jobs(scheduler, prescription: Prescription) -> None:
    if getattr(prescription, "kind", "drug") == "supplement":
        return
    now = datetime.now(TZ)
    for label, days_before in (("3d", 3), ("1d", 1), ("0d", 0)):
        when_date = prescription.end_date - timedelta(days=days_before)
        when = datetime.combine(
            when_date, time(9, 0), tzinfo=TZ
        )
        if when <= now:
            continue
        scheduler.add_job(
            fire_end_reminder,
            trigger=DateTrigger(run_date=when),
            args=[prescription.id, days_before],
            id=job_id_end(prescription.id, label),
            replace_existing=True,
            misfire_grace_time=3600,
        )


def register_meal_jobs(user: User) -> None:
    """Create cron jobs for meal-time warnings (10 minutes before each meal)."""
    scheduler = get_scheduler()
    for slot in ("breakfast", "lunch", "dinner"):
        t = slot_to_time(user, slot)
        minute = t.minute - 10
        hour = t.hour
        if minute < 0:
            minute += 60
            hour -= 1
        if hour < 0:
            hour = 23
        scheduler.add_job(
            fire_meal_warning,
            trigger=CronTrigger(hour=hour, minute=minute, timezone=TZ),
            args=[user.id, slot],
            id=job_id_meal(user.id, slot),
            replace_existing=True,
        )


def register_weekly_report(user: User) -> None:
    scheduler = get_scheduler()
    scheduler.add_job(
        fire_weekly_report,
        trigger=CronTrigger(day_of_week="sun", hour=22, minute=0, timezone=TZ),
        args=[user.id],
        id=job_id_weekly(user.id),
        replace_existing=True,
    )


async def cancel_prescription_jobs(prescription_id: int) -> None:
    scheduler = get_scheduler()
    async with get_session() as session:
        rows = await session.execute(
            select(DoseEvent.id).where(DoseEvent.prescription_id == prescription_id)
        )
        for (eid,) in rows.all():
            for jid in (job_id_dose(eid), f"dose-fu:{eid}", f"se-ci:{eid}"):
                try:
                    scheduler.remove_job(jid)
                except Exception:
                    pass
    for label in ("3d", "1d", "0d"):
        try:
            scheduler.remove_job(job_id_end(prescription_id, label))
        except Exception:
            pass


async def rehydrate_from_db() -> None:
    """Called at startup — re-register jobs for all active prescriptions."""
    scheduler = get_scheduler()
    now = datetime.now(TZ)
    async with get_session() as session:
        users = (await session.execute(select(User))).scalars().all()
        for user in users:
            register_meal_jobs(user)
            register_weekly_report(user)

        active_rx = (
            await session.execute(
                select(Prescription).where(Prescription.status == "active")
            )
        ).scalars().all()
        for rx in active_rx:
            _add_end_jobs(scheduler, rx)

        pending_events = (
            await session.execute(
                select(DoseEvent).where(DoseEvent.status == "pending")
            )
        ).scalars().all()
        for ev in pending_events:
            scheduled_at = ev.scheduled_at.replace(tzinfo=TZ)
            if scheduled_at < now:
                continue
            _add_dose_job(scheduler, ev.id, scheduled_at, slot="")


async def fire_dose_reminder(event_id: int, slot: str) -> None:
    from src.db.models import DoseEvent as _DoseEvent  # local import for pickling

    async with get_session() as session:
        event = await session.get(_DoseEvent, event_id)
        if event is None or event.status != "pending":
            return
        prescription = await session.get(Prescription, event.prescription_id)
        if prescription is None or prescription.status != "active":
            return
        ingredients_rows = (
            await session.execute(
                select(Ingredient).where(Ingredient.prescription_id == prescription.id)
            )
        ).scalars().all()
        user = await session.get(User, prescription.user_id)
        if user is None:
            return

    text = messages.dose_reminder_text(prescription, ingredients_rows, slot)
    await _bot().send_message(
        chat_id=user.telegram_chat_id,
        text=with_disclaimer(text),
        parse_mode="Markdown",
        reply_markup=messages.dose_reminder_keyboard(event_id),
    )

    scheduler = get_scheduler()
    scheduler.add_job(
        fire_dose_followup_if_unanswered,
        trigger=DateTrigger(run_date=datetime.now(TZ) + timedelta(minutes=30)),
        args=[event_id, slot],
        id=f"dose-fu:{event_id}",
        replace_existing=True,
    )


async def fire_dose_followup_if_unanswered(event_id: int, slot: str) -> None:
    async with get_session() as session:
        event = await session.get(DoseEvent, event_id)
        if event is None:
            return
        if event.status != "pending":
            return
        event.status = "missed"
        await session.commit()

        prescription = await session.get(Prescription, event.prescription_id)
        user = await session.get(User, prescription.user_id) if prescription else None
    if user is None:
        return
    await _bot().send_message(
        chat_id=user.telegram_chat_id,
        text=with_disclaimer("⏰ 복약 응답이 없어 *놓침*으로 기록했습니다."),
        parse_mode="Markdown",
    )


async def schedule_side_effect_checkin(event_id: int) -> None:
    scheduler = get_scheduler()
    scheduler.add_job(
        fire_side_effect_checkin,
        trigger=DateTrigger(run_date=datetime.now(TZ) + timedelta(hours=1)),
        args=[event_id],
        id=f"se-ci:{event_id}",
        replace_existing=True,
    )


async def fire_side_effect_checkin(event_id: int) -> None:
    async with get_session() as session:
        event = await session.get(DoseEvent, event_id)
        if event is None or event.status != "taken":
            return
        prescription = await session.get(Prescription, event.prescription_id)
        if prescription is None:
            return
        ingredients_rows = (
            await session.execute(
                select(Ingredient).where(Ingredient.prescription_id == prescription.id)
            )
        ).scalars().all()
        user = await session.get(User, prescription.user_id)
    if user is None:
        return
    names = ", ".join(ing.name for ing in ingredients_rows[:3])
    await _bot().send_message(
        chat_id=user.telegram_chat_id,
        text=with_disclaimer(messages.side_effect_prompt_text(names)),
        parse_mode="Markdown",
        reply_markup=messages.side_effect_symptom_keyboard(event_id),
    )


async def fire_meal_warning(user_id: int, slot: str) -> None:
    from datetime import date as _date

    today = _date.today()
    async with get_session() as session:
        user = await session.get(User, user_id)
        if user is None:
            return
        active_rx = (
            await session.execute(
                select(Prescription).where(
                    Prescription.user_id == user_id,
                    Prescription.status == "active",
                    Prescription.start_date <= today,
                    Prescription.end_date >= today,
                )
            )
        ).scalars().all()
        if not active_rx:
            return
        cache = (
            await session.execute(
                select(MealWarningCache).where(
                    MealWarningCache.user_id == user_id,
                    MealWarningCache.meal_slot == slot,
                    MealWarningCache.date == today,
                )
            )
        ).scalar_one_or_none()

        if cache is None:
            foods: list[dict[str, str]] = []
            seen: set[str] = set()
            for rx in active_rx:
                ingredients_rows = (
                    await session.execute(
                        select(Ingredient).where(Ingredient.prescription_id == rx.id)
                    )
                ).scalars().all()
                for ing in ingredients_rows:
                    for fi in ing.food_interactions_json or []:
                        food = fi.get("food")
                        if not food or food in seen:
                            continue
                        seen.add(food)
                        foods.append(
                            {
                                "food": food,
                                "severity": fi.get("severity", "medium"),
                                "note": fi.get("note", ""),
                            }
                        )
            cache = MealWarningCache(
                user_id=user_id,
                meal_slot=slot,
                date=today,
                foods_to_avoid_json=foods,
            )
            session.add(cache)

    text = messages.meal_warning_text(slot, cache.foods_to_avoid_json or [])
    if not text:
        return
    await _bot().send_message(
        chat_id=user.telegram_chat_id,
        text=with_disclaimer(text),
        parse_mode="Markdown",
    )


async def fire_end_reminder(prescription_id: int, days_before: int) -> None:
    async with get_session() as session:
        prescription = await session.get(Prescription, prescription_id)
        if prescription is None:
            return
        user = await session.get(User, prescription.user_id)
        if days_before == 0 and prescription.status == "active":
            prescription.status = "completed"
            await session.commit()
    if user is None:
        return
    await _bot().send_message(
        chat_id=user.telegram_chat_id,
        text=with_disclaimer(messages.end_soon_text(prescription, days_before)),
        parse_mode="Markdown",
    )


async def fire_weekly_report(user_id: int) -> None:
    from src.bot.handlers import build_weekly_report

    async with get_session() as session:
        user = await session.get(User, user_id)
    if user is None:
        return
    text = await build_weekly_report(user_id)
    await _bot().send_message(
        chat_id=user.telegram_chat_id,
        text=with_disclaimer(text),
        parse_mode="Markdown",
    )
