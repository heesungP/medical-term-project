from __future__ import annotations

from datetime import date, datetime, time
from typing import Any

from sqlalchemy import (
    JSON,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "user"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    telegram_chat_id: Mapped[int] = mapped_column(Integer, unique=True, index=True)
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Seoul")

    breakfast_time: Mapped[time] = mapped_column(Time)
    lunch_time: Mapped[time] = mapped_column(Time)
    dinner_time: Mapped[time] = mapped_column(Time)
    bedtime: Mapped[time] = mapped_column(Time)

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    prescriptions: Mapped[list["Prescription"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )
    side_effects: Mapped[list["SideEffectLog"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class Prescription(Base):
    __tablename__ = "prescription"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    image_file_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    parsed_raw_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    pharmacy_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    prescribed_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    days: Mapped[int] = mapped_column(Integer)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(16), default="active")
    kind: Mapped[str] = mapped_column(String(16), default="drug")

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user: Mapped[User] = relationship(back_populates="prescriptions")
    ingredients: Mapped[list["Ingredient"]] = relationship(
        back_populates="prescription", cascade="all, delete-orphan"
    )
    dose_events: Mapped[list["DoseEvent"]] = relationship(
        back_populates="prescription", cascade="all, delete-orphan"
    )


class Ingredient(Base):
    __tablename__ = "ingredient"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    prescription_id: Mapped[int] = mapped_column(ForeignKey("prescription.id"))

    name: Mapped[str] = mapped_column(String(128))
    dose: Mapped[str | None] = mapped_column(String(64), nullable=True)
    daily_amount: Mapped[str | None] = mapped_column(String(64), nullable=True)

    purpose: Mapped[str | None] = mapped_column(String(512), nullable=True)
    precautions: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    food_interactions_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list
    )

    mfds_item_seq: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str] = mapped_column(String(16), default="llm")

    times_per_day: Mapped[int | None] = mapped_column(Integer, nullable=True)
    meal_relation: Mapped[str | None] = mapped_column(String(16), nullable=True)
    dose_slots_json: Mapped[list[str]] = mapped_column(JSON, default=list)

    prescription: Mapped[Prescription] = relationship(back_populates="ingredients")


class DoseEvent(Base):
    __tablename__ = "dose_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    prescription_id: Mapped[int] = mapped_column(ForeignKey("prescription.id"))
    scheduled_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    responded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    prescription: Mapped[Prescription] = relationship(back_populates="dose_events")


class MealWarningCache(Base):
    __tablename__ = "meal_warning_cache"
    __table_args__ = (
        UniqueConstraint("user_id", "meal_slot", "date", name="uq_meal_cache"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    meal_slot: Mapped[str] = mapped_column(String(16))
    date: Mapped[date] = mapped_column(Date)
    foods_to_avoid_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)


class SideEffectLog(Base):
    __tablename__ = "side_effect_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("user.id"))
    prescription_id: Mapped[int | None] = mapped_column(
        ForeignKey("prescription.id"), nullable=True
    )
    ingredient_id: Mapped[int | None] = mapped_column(
        ForeignKey("ingredient.id"), nullable=True
    )

    symptom: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16), default="mild")
    note: Mapped[str | None] = mapped_column(String(512), nullable=True)
    noted_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user: Mapped[User] = relationship(back_populates="side_effects")
