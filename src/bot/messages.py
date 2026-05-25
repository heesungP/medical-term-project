from __future__ import annotations

from datetime import date, datetime

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from src.agents.ingredient_agent import EnrichedIngredient
from src.db.models import DoseEvent, Ingredient, Prescription, SideEffectLog


SOURCE_BADGE = {
    "mfds": "📘 식약처",
    "merged": "📘 식약처+🤖 AI",
    "llm": "🤖 AI",
}

SLOT_KOREAN = {
    "breakfast": "아침",
    "lunch": "점심",
    "dinner": "저녁",
    "bedtime": "취침 전",
}

MEAL_RELATION_KOREAN = {
    "before": "식전",
    "after": "식후",
    "any": "식사 무관",
}


def welcome_text() -> str:
    return (
        "👋 안녕하세요, 복약·영양제 도우미 봇입니다.\n\n"
        "약 봉투 사진을 보내주시면\n"
        " • 성분을 읽어 정리하고\n"
        " • 복약 시간마다 알려드리고\n"
        " • 식사 시 피할 음식을 안내하고\n"
        " • 부작용·처방 이력까지 추적합니다.\n\n"
        "영양제는 `/supplement` 후 라벨 사진을 보내거나,\n"
        "`/supplement add 비타민D` 같이 성분명으로 바로 등록할 수 있습니다.\n\n"
        "먼저 /settime 으로 식사 시간을 설정하시거나, 바로 약 봉투/영양제 사진을 전송해 보세요.\n"
        "전체 커맨드는 /help 또는 `/` 입력으로 확인할 수 있습니다."
    )


def render_prescription_summary(
    parsed_days: int | None,
    parsed_time_slots: list[str],
    parsed_meal_relation: str | None,
    ingredients: list[EnrichedIngredient],
    pharmacy: str | None,
    kind: str = "drug",
) -> str:
    is_supp = kind == "supplement"
    lines: list[str] = []
    if pharmacy:
        lines.append(f"🏥 *{pharmacy}*")
    if is_supp:
        slots_text = ", ".join(SLOT_KOREAN.get(s, s) for s in parsed_time_slots) or "시간대 자동 결정"
        days_text = f"{parsed_days}일치" if parsed_days else "지속 섭취"
        lines.append(f"🥗 *영양제* · {days_text} · {slots_text}")
    else:
        lines.append(
            f"📅 {parsed_days or '?'}일치 · "
            f"{MEAL_RELATION_KOREAN.get(parsed_meal_relation or '', '식사 관계 미상')} · "
            f"{', '.join(SLOT_KOREAN.get(s, s) for s in parsed_time_slots) or '시간대 미확인'}"
        )
    lines.append("")
    lines.append("🥗 *성분*" if is_supp else "💊 *성분*")
    for ing in ingredients:
        badge = SOURCE_BADGE.get(ing.source, "🤖 AI")
        dose = f" `{ing.dose}`" if ing.dose else ""
        lines.append(f"• *{ing.name}*{dose}  {badge}")
        daily = getattr(ing, "daily_amount", None)
        if daily and daily != ing.dose:
            lines.append(f"   📊 1일 권장: `{daily}`")
        if ing.purpose:
            lines.append(f"   – {ing.purpose}")
        if ing.precautions:
            lines.append(f"   ⚠️ {ing.precautions}")
        if ing.food_interactions:
            top = ing.food_interactions[:3]
            lines.append(
                "   🍽️ 피할 음식: "
                + ", ".join(
                    f"{fi.get('food','?')}"
                    + (f"({fi.get('severity')})" if fi.get("severity") else "")
                    for fi in top
                )
            )
    return "\n".join(lines)


def prescription_confirm_keyboard(draft_key: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ 등록", callback_data=f"px:register:{draft_key}"),
                InlineKeyboardButton("❌ 취소", callback_data=f"px:cancel:{draft_key}"),
            ]
        ]
    )


def dose_reminder_text(
    prescription: Prescription, ingredients: list[Ingredient], slot: str | None
) -> str:
    slot_label = SLOT_KOREAN.get(slot or "", "복용 시간")
    is_supp = getattr(prescription, "kind", "drug") == "supplement"
    if is_supp:
        # 영양제는 함량이 핵심이므로 매 알람에 같이 표시
        lines = [f"⏰ *{slot_label} 영양제 섭취 시간입니다*"]
        for ing in ingredients:
            dose = getattr(ing, "dose", None)
            line = f"🥗 *{ing.name}*"
            if dose:
                line += f" `{dose}`"
            lines.append(line)
        return "\n".join(lines)
    names = ", ".join(ing.name for ing in ingredients)
    return f"⏰ *{slot_label} 복약 시간입니다*\n💊 {names}"


def dose_reminder_keyboard(dose_event_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ 먹었어요", callback_data=f"dose:taken:{dose_event_id}"),
                InlineKeyboardButton("⏱ 30분 뒤", callback_data=f"dose:snooze:{dose_event_id}"),
                InlineKeyboardButton("⏭ 건너뜀", callback_data=f"dose:skip:{dose_event_id}"),
            ]
        ]
    )


def side_effect_prompt_text(names: str) -> str:
    return (
        f"🩺 *{names}* 복용 후 이상 증상 있었나요?\n"
        "없으면 [없음] 눌러주세요."
    )


def side_effect_symptom_keyboard(dose_event_id: int) -> InlineKeyboardMarkup:
    symptoms = ["없음", "속쓰림", "어지러움", "졸음", "발진", "기타"]
    buttons = [
        [InlineKeyboardButton(s, callback_data=f"se:sym:{dose_event_id}:{s}")]
        for s in symptoms
    ]
    return InlineKeyboardMarkup(buttons)


def side_effect_severity_keyboard(log_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("가벼움", callback_data=f"se:sev:{log_id}:mild"),
                InlineKeyboardButton("보통", callback_data=f"se:sev:{log_id}:moderate"),
                InlineKeyboardButton("심함", callback_data=f"se:sev:{log_id}:severe"),
            ]
        ]
    )


def meal_warning_text(
    slot: str, items: list[dict[str, str]]
) -> str:
    slot_label = SLOT_KOREAN.get(slot, slot)
    if not items:
        return ""
    lines = [f"🍽️ *{slot_label} 식사 전 안내* — 복용 중인 약과의 상호작용"]
    for it in items[:6]:
        food = it.get("food", "?")
        note = it.get("note", "")
        lines.append(f" • {food} — {note}")
    return "\n".join(lines)


def end_soon_text(prescription: Prescription, days_left: int) -> str:
    if days_left <= 0:
        return (
            f"🔔 오늘이 처방 #{prescription.id}의 마지막 복용일입니다.\n"
            "증상이 지속되면 재처방을 고려해 주세요."
        )
    return (
        f"🔔 처방 #{prescription.id}가 {days_left}일 후 종료됩니다.\n"
        "증상이 지속되면 재처방 일정을 잡아두세요."
    )


def list_active_text(prescriptions: list[Prescription]) -> str:
    if not prescriptions:
        return (
            "현재 활성 처방/영양제가 없습니다.\n"
            "약 봉투 사진을 보내거나 `/supplement` 로 영양제를 등록해 보세요."
        )
    drugs = [p for p in prescriptions if getattr(p, "kind", "drug") != "supplement"]
    supps = [p for p in prescriptions if getattr(p, "kind", "drug") == "supplement"]
    lines: list[str] = []
    if drugs:
        lines.append("📋 *활성 처방*")
        for p in drugs:
            names = ", ".join(ing.name for ing in p.ingredients[:5])
            lines.append(
                f"#{p.id} — {p.start_date:%m/%d} ~ {p.end_date:%m/%d} "
                f"({p.days}일)\n    {names}"
            )
    if supps:
        if drugs:
            lines.append("")
        lines.append("🥗 *복용 중 영양제*")
        for p in supps:
            entries = []
            for ing in p.ingredients[:5]:
                dose = getattr(ing, "dose", None)
                daily = getattr(ing, "daily_amount", None)
                detail = dose or ""
                if daily and daily != dose:
                    detail = f"{detail}/{daily}일" if detail else f"1일 {daily}"
                entries.append(f"{ing.name}" + (f" ({detail})" if detail else ""))
            lines.append(
                f"#{p.id} — {p.start_date:%m/%d} 부터 (지속)\n    {', '.join(entries)}"
            )
    return "\n".join(lines)


def today_schedule_text(
    now: datetime, events: list[DoseEvent]
) -> str:
    if not events:
        return "오늘 남은 복약 일정이 없습니다."
    lines = ["📅 *오늘 복약 일정*"]
    for ev in events:
        flag = {"pending": "⏳", "taken": "✅", "missed": "⛔", "snoozed": "⏱"}.get(
            ev.status, "•"
        )
        lines.append(f"{flag} {ev.scheduled_at:%H:%M}  처방 #{ev.prescription_id}")
    return "\n".join(lines)


def history_text(
    prescriptions: list[Prescription],
    stats_by_rx: dict[int, dict[str, int]],
    side_effects_by_rx: dict[int, list[SideEffectLog]],
    title: str = "처방 이력",
) -> str:
    if not prescriptions:
        return "처방 이력이 없습니다."
    lines = [f"📜 *{title}*"]
    for p in prescriptions:
        names = ", ".join(ing.name for ing in p.ingredients[:4])
        st = stats_by_rx.get(p.id, {})
        total = st.get("total", 0)
        taken = st.get("taken", 0)
        rate = f"{(taken / total * 100):.0f}%" if total else "N/A"
        ses = side_effects_by_rx.get(p.id, [])
        se_summary = _summarize_side_effects(ses)
        lines.append(
            f"\n📋 {p.start_date:%Y-%m-%d} ~ {p.end_date:%Y-%m-%d} "
            f"({p.pharmacy_name or '약국'}, {p.days}일) [{p.status}]"
        )
        lines.append(f"   • {names}")
        lines.append(f"   • 복약률 {rate} ({taken}/{total}){se_summary}")
    return "\n".join(lines)


def weekly_report_text(
    total: int,
    taken: int,
    missed: int,
    top_side_effects: list[tuple[str, int]],
    active_count: int,
) -> str:
    rate = f"{(taken / total * 100):.0f}%" if total else "N/A"
    lines = [
        "📊 *주간 리포트*",
        f"복약률: {rate} ({taken}/{total})",
        f"미응답/놓침: {missed}건",
        f"활성 처방: {active_count}개",
    ]
    if top_side_effects:
        lines.append("\n*부작용 기록 Top 3*")
        for sym, cnt in top_side_effects:
            lines.append(f" • {sym} ×{cnt}")
    return "\n".join(lines)


def _summarize_side_effects(events: list[SideEffectLog]) -> str:
    if not events:
        return ""
    counts: dict[str, int] = {}
    for ev in events:
        counts[ev.symptom] = counts.get(ev.symptom, 0) + 1
    parts = ", ".join(f"{sym}×{cnt}" for sym, cnt in counts.items())
    return f", 부작용 {len(events)}건({parts})"


def format_date(d: date) -> str:
    return d.strftime("%Y-%m-%d")
