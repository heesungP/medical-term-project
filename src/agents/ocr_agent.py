from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from openai import AsyncOpenAI

from src.config import settings

_client = AsyncOpenAI(api_key=settings.openai_api_key)


OCR_SCHEMA_INSTRUCTION = """
너는 한국 약국 약 봉투 OCR 결과 텍스트를 구조화하는 파서다.
주어진 텍스트로부터 아래 JSON 스키마로만 출력해라. 설명 문장이나 코드블록 없이 JSON 한 덩어리만.

{
  "pharmacy": <약국명 or null>,
  "prescribed_date": <"YYYY-MM-DD" or null>,
  "days": <정수 총 처방 일수 or null>,
  "doses_per_day": <하루 복용 횟수 or null>,
  "meal_relation": <"before" | "after" | "any" or null>,
  "time_slots": [<"breakfast"|"lunch"|"dinner"|"bedtime">, ...],
  "ingredients": [
    { "name": <정규화된 한국어 성분명>,
      "raw": <OCR 원문 그대로>,
      "dose": <용량 문자열 or null> }
  ]
}

규칙:
- 불명확한 필드는 null 또는 빈 배열 [].
- "1일 3회 식후 30분" 같은 표현 → doses_per_day=3, meal_relation="after", time_slots=["breakfast","lunch","dinner"]
- "취침 전" 표현 → time_slots에 "bedtime" 포함
- 성분명은 한자/영문 혼용이어도 한국어 상용 표기로 정규화 (예: "Acetaminophen" → "아세트아미노펜").
- 원본이 의심스러우면 raw 필드에 OCR 원문을 그대로 남겨 추적 가능하게 한다.
- 용량은 "500mg", "10mL" 같이 단위 붙여서 문자열로.
""".strip()


OCR_SUPPLEMENT_INSTRUCTION = """
너는 한국에서 판매되는 영양제(건강기능식품) 라벨 OCR 텍스트를 구조화하는 파서다.
약 봉투가 아니라 통/박스 라벨 기준이다. 아래 JSON 스키마로만 출력해라.

{
  "pharmacy": null,
  "prescribed_date": null,
  "days": <라벨에 표기된 총 섭취 일수 or null. 라벨에 "60정 1일 1정" 같은 표기가 있으면 60 같은 값 추정 가능>,
  "doses_per_day": <하루 섭취 횟수 or null. 라벨의 "1일 N회/정" 기준>,
  "meal_relation": <"before" | "after" | "any" or null. 라벨에 명시 없으면 "any">,
  "time_slots": [<"breakfast"|"lunch"|"dinner"|"bedtime">, ...],
  "ingredients": [
    {
      "name": <정규화된 한국어 성분명. 예: "비타민 C", "오메가-3", "마그네슘">,
      "raw": <OCR 원문 그대로>,
      "dose": <**1정/1캡슐/1포 당 함량** 문자열 or null. 예: "1000IU", "500mg", "300mg">,
      "daily_amount": <**1일 권장 섭취량(총량)** 문자열 or null. RDA% 도 같이 잡으면 "1000IU (RDA 100%)" 처럼.>
    }
  ]
}

규칙:
- 제품명(브랜드)이 아니라 **주성분/원료명**을 ingredients 에 담는다.
- 함량 추출이 영양제에서는 핵심이다. **dose 와 daily_amount 를 절대로 합치지 말고 분리**해서 잡아라.
  - 예) "비타민D 1정당 500IU, 1일 2정 (1000IU)" → dose="500IU", daily_amount="1000IU"
  - 예) "마그네슘 1정당 200mg, 1일 1정" → dose="200mg", daily_amount="200mg"
  - 라벨에 1일 권장량이 명시 안 됐고 doses_per_day 가 잡히면 dose × doses_per_day 로 계산해서 daily_amount 채워라.
  - 한 쪽만 명시되고 다른 쪽 추정이 불가능하면 추정한 쪽만 채우고 나머진 null.
- RDA(영양소 기준치) % 가 라벨에 보이면 daily_amount 에 괄호로 병기. 예: "60mg (RDA 60%)".
- 영양제는 보통 식사 시간 기준이 약하므로 time_slots 가 불명확하면 ["breakfast"] 하나만.
- "1일 1정" 만 표기되고 시간대가 없으면 doses_per_day=1, time_slots=["breakfast"].
- 라벨에 총 일수 표기가 전혀 없으면 days=null (무기한 섭취로 처리됨).
- pharmacy/prescribed_date 는 항상 null.
""".strip()


@dataclass
class ParsedPrescription:
    pharmacy: str | None
    prescribed_date: str | None
    days: int | None
    doses_per_day: int | None
    meal_relation: str | None
    time_slots: list[str]
    ingredients: list[dict[str, Any]]
    raw_json: dict[str, Any]


async def structure(ocr_text: str, kind: str = "drug") -> ParsedPrescription:
    system_prompt = (
        OCR_SUPPLEMENT_INSTRUCTION if kind == "supplement" else OCR_SCHEMA_INSTRUCTION
    )
    resp = await _client.chat.completions.create(
        model=settings.openai_model,
        response_format={"type": "json_object"},
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"OCR 텍스트:\n{ocr_text}"},
        ],
        temperature=0.1,
    )
    content = resp.choices[0].message.content or "{}"
    data: dict[str, Any] = json.loads(content)

    return ParsedPrescription(
        pharmacy=data.get("pharmacy"),
        prescribed_date=data.get("prescribed_date"),
        days=data.get("days"),
        doses_per_day=data.get("doses_per_day"),
        meal_relation=data.get("meal_relation"),
        time_slots=list(data.get("time_slots") or []),
        ingredients=list(data.get("ingredients") or []),
        raw_json=data,
    )
