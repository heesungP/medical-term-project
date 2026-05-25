from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path

from src.config import settings


@dataclass(frozen=True)
class OcrLine:
    text: str
    confidence: float
    bbox: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class OcrResult:
    lines: list[OcrLine]
    min_confidence: float
    avg_confidence: float

    @property
    def joined_text(self) -> str:
        return "\n".join(line.text for line in self.lines)


class PaddleOcrEngine:
    _instance: "PaddleOcrEngine | None" = None

    def __init__(self) -> None:
        os.environ.setdefault(
            "PADDLEOCR_HOME", str(Path(settings.paddleocr_home).resolve())
        )
        from paddleocr import PaddleOCR

        self._ocr = PaddleOCR(
            use_angle_cls=True,
            lang=settings.paddle_ocr_lang,
            use_gpu=settings.paddle_ocr_use_gpu,
            show_log=False,
        )

    @classmethod
    def instance(cls) -> "PaddleOcrEngine":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def _run_sync(self, image_path: str) -> OcrResult:
        raw = self._ocr.ocr(image_path, cls=True)
        lines: list[OcrLine] = []
        # raw: [[[bbox, (text, conf)], ...]] for each page
        if not raw or raw[0] is None:
            return OcrResult(lines=[], min_confidence=0.0, avg_confidence=0.0)
        page = raw[0]
        for entry in page:
            box, (text, conf) = entry
            lines.append(
                OcrLine(
                    text=text,
                    confidence=float(conf),
                    bbox=tuple(tuple(p) for p in box),
                )
            )
        lines = _sort_lines_topleft(lines)
        if lines:
            confs = [line.confidence for line in lines]
            return OcrResult(
                lines=lines,
                min_confidence=min(confs),
                avg_confidence=sum(confs) / len(confs),
            )
        return OcrResult(lines=[], min_confidence=0.0, avg_confidence=0.0)

    async def extract(self, image_path: str) -> OcrResult:
        return await asyncio.to_thread(self._run_sync, image_path)


def _sort_lines_topleft(lines: list[OcrLine]) -> list[OcrLine]:
    def key(line: OcrLine) -> tuple[float, float]:
        ys = [pt[1] for pt in line.bbox]
        xs = [pt[0] for pt in line.bbox]
        return (round(sum(ys) / len(ys) / 12) * 12, sum(xs) / len(xs))

    return sorted(lines, key=key)
