from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import asdict, dataclass
from typing import Any

from openai import AsyncOpenAI

from src.config import settings
from src.publicapi.mfds_client import MfdsItem, get_client

logger = logging.getLogger(__name__)

_client = AsyncOpenAI(api_key=settings.openai_api_key)

INGREDIENT_SYSTEM = """
너는 한국어 복약 안내를 작성하는 어시스턴트다.
공공 API(식약처)에서 제공된 허가정보가 주어지면 이를 **사실 근거**로 삼고,
없거나 빈약한 경우에만 일반 지식으로 보완한다. 불확실하면 일반적 주의만 제공하고
확정적 표현을 피한다.

각 성분에 대해 아래 스키마의 JSON 객체를 배열로 반환하라. 설명 없이 JSON만:

{
  "items": [
    {
      "name": <성분명>,
      "purpose": <효능·증상 완화 목적을 한 문장으로>,
      "precautions": <복용 시 주의점 1~3문장>,
      "food_interactions": [
        {"food": <음식/음료>, "severity": "low"|"medium"|"high", "note": <이유 간결>}
      ],
      "dose_slots": [<"breakfast"|"lunch"|"dinner"|"bedtime">],
      "meal_relation": "before"|"after"|"any",
      "source": "mfds"|"merged"|"llm"
    }
  ]
}

규칙:
- food_interactions는 한국 식단 기준(커피·자몽·유제품·술·홍차 등) 우선.
- 공공 API 정보가 제공되면 source="merged" 또는 "mfds", 아니면 "llm".
- dose_slots는 일반 복용 패턴이 명확하지 않으면 빈 배열.
""".strip()


SUPPLEMENT_SYSTEM = """
너는 한국 영양제(건강기능식품) 섭취 안내를 작성하는 어시스턴트다.
식약처 의약품 API는 영양제를 포함하지 않으므로 일반 영양학 지식 + 라벨에 표기된 정보로만 답한다.
의학적 효능을 단정하지 말고 "도움을 줄 수 있다"는 정도의 보수적 표현을 쓴다.

각 성분에 대해 아래 스키마의 JSON 객체를 배열로 반환하라. 설명 없이 JSON만:

{
  "items": [
    {
      "name": <성분명>,
      "purpose": <어떤 영양 보충/기능에 도움이 되는지 한 문장>,
      "precautions": <과다 섭취 주의·약과의 상호작용·임산부 주의 등 1~3문장>,
      "food_interactions": [
        {"food": <음식/음료/약>, "severity": "low"|"medium"|"high", "note": <이유 간결>}
      ],
      "dose_slots": [<"breakfast"|"lunch"|"dinner"|"bedtime">],
      "meal_relation": "before"|"after"|"any",
      "source": "llm"
    }
  ]
}

규칙:
- 지용성 비타민(A·D·E·K), 오메가-3 등은 meal_relation="after" (지방과 함께 흡수).
- 철분은 공복 + 비타민C 동반 흡수 좋음, 칼슘은 흡수 방해. food_interactions 에 명시.
- 마그네슘은 취침 전 권장 → dose_slots=["bedtime"] 우선.
- 카페인·홍차·녹차는 철분/칼슘 흡수 방해, 와파린/항응고제 복용자는 비타민K/오메가3 주의.
- source 는 항상 "llm".
""".strip()


@dataclass
class EnrichedIngredient:
    name: str
    purpose: str | None
    precautions: str | None
    food_interactions: list[dict[str, Any]]
    dose_slots: list[str]
    meal_relation: str | None
    source: str
    mfds_item_seq: str | None = None
    dose: str | None = None
    daily_amount: str | None = None
    raw: str | None = None


async def enrich(
    ingredients: list[dict[str, Any]], kind: str = "drug"
) -> list[EnrichedIngredient]:
    """성분 리스트 → MFDS 조회(약일 때만) + LLM 병합 결과.

    ingredients 각 원소는 ocr_agent.ParsedPrescription.ingredients 의
    dict (name / raw / dose 포함). kind="supplement" 면 MFDS 조회를 건너뛰고
    영양제 전용 프롬프트로 LLM 만 사용.
    """
    if not ingredients:
        return []

    is_supplement = kind == "supplement"

    if is_supplement:
        mfds_results = [None] * len(ingredients)
    else:
        mfds_client = get_client()
        mfds_results = await asyncio.gather(
            *[mfds_client.lookup_item(item["name"]) for item in ingredients]
        )

    mfds_context = []
    for idx, (ing, mfds) in enumerate(zip(ingredients, mfds_results)):
        mfds_context.append(
            {
                "index": idx,
                "name": ing.get("name"),
                "raw": ing.get("raw"),
                "dose": ing.get("dose"),
                "daily_amount": ing.get("daily_amount"),
                "mfds": _mfds_as_dict(mfds),
            }
        )

    system_prompt = SUPPLEMENT_SYSTEM if is_supplement else INGREDIENT_SYSTEM
    user_intro = (
        "다음 영양제 성분 배열을 분석해라. 라벨 OCR + 일반 영양학 지식만 사용.\n\n"
        if is_supplement
        else "다음 성분 배열을 분석해라. mfds 필드가 null이면 공공 API 미매칭이다.\n\n"
    )
    resp = await _client.chat.completions.create(
        model=settings.openai_model,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": user_intro + json.dumps(mfds_context, ensure_ascii=False),
            },
        ],
        temperature=0.2,
    )
    content = resp.choices[0].message.content or "{}"
    data: dict[str, Any] = json.loads(content)
    items = data.get("items") or []

    enriched: list[EnrichedIngredient] = []
    for idx, raw_item in enumerate(items):
        source_ing = ingredients[idx] if idx < len(ingredients) else {}
        mfds = mfds_results[idx] if idx < len(mfds_results) else None
        enriched.append(
            EnrichedIngredient(
                name=raw_item.get("name") or source_ing.get("name", ""),
                purpose=raw_item.get("purpose"),
                precautions=raw_item.get("precautions"),
                food_interactions=list(raw_item.get("food_interactions") or []),
                dose_slots=list(raw_item.get("dose_slots") or []),
                meal_relation=raw_item.get("meal_relation"),
                source=raw_item.get("source") or ("merged" if mfds else "llm"),
                mfds_item_seq=mfds.item_seq if mfds else None,
                dose=source_ing.get("dose"),
                daily_amount=source_ing.get("daily_amount"),
                raw=source_ing.get("raw"),
            )
        )
    return enriched


def _mfds_as_dict(item: MfdsItem | None) -> dict[str, Any] | None:
    if item is None:
        return None
    d = asdict(item)
    return {k: v for k, v in d.items() if v is not None}
