"""Smoke test for OCR → structure parser.

Requires OPENAI_API_KEY; skipped otherwise. This validates the LLM parser
can produce the expected JSON schema from representative OCR text blocks.
Run manually with:  python -m tests.test_ocr_parse
"""

from __future__ import annotations

import asyncio
import os
import sys

SAMPLE_OCR_TEXT = """
○○약국
처방일 2026-04-20
1일 3회 식후 30분 3일분

아세트아미노펜 500mg
슈도에페드린염산염 60mg
클로르페니라민말레산염 2mg
""".strip()


async def _run() -> int:
    if not os.environ.get("OPENAI_API_KEY"):
        print("SKIP: OPENAI_API_KEY not set")
        return 0
    from src.agents.ocr_agent import structure

    result = await structure(SAMPLE_OCR_TEXT)
    assert result.days == 3, f"days expected 3, got {result.days}"
    assert result.doses_per_day == 3
    assert result.meal_relation == "after"
    assert any(
        "아세트아미노펜" in (ing.get("name") or "") for ing in result.ingredients
    ), f"missing 아세트아미노펜: {result.ingredients}"
    print("OK", result.days, result.doses_per_day, result.meal_relation)
    print([i.get("name") for i in result.ingredients])
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_run()))
