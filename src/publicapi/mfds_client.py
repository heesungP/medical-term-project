from __future__ import annotations

import logging
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import httpx

from src.config import settings

logger = logging.getLogger(__name__)

ITEM_INFO_URL = (
    "https://apis.data.go.kr/1471000/DrugPrdtPrmsnInfoService07/getDrugPrdtPrmsnDtlInq06"
)
DUR_URL = (
    "https://apis.data.go.kr/1471000/DURPrdlstInfoService03/getUsjntTabooInfoList03"
)


@dataclass
class MfdsItem:
    item_seq: str | None
    item_name: str | None
    ingredients: str | None
    efficacy: str | None
    usage: str | None
    precautions: str | None


@dataclass
class DurItem:
    item_name: str | None
    taboo_mix: str | None
    prohibit_content: str | None


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class MfdsClient:
    def __init__(self, api_key: str | None = None, timeout: float = 10.0) -> None:
        self._api_key = api_key or settings.public_data_api_key
        self._timeout = timeout

    async def _get(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        if not self._api_key:
            logger.info("public_data_api_key not set — skipping MFDS lookup")
            return {}
        full = {"serviceKey": self._api_key, "type": "json", **params}
        async with httpx.AsyncClient(timeout=self._timeout) as client:
            try:
                resp = await client.get(url, params=full)
                resp.raise_for_status()
                return resp.json()
            except (httpx.HTTPError, ValueError) as exc:
                logger.warning("MFDS call failed for %s: %s", url, exc)
                return {}

    async def lookup_item(self, name: str) -> MfdsItem | None:
        cached = _cached_item(name)
        if cached is not None:
            return cached
        data = await self._get(
            ITEM_INFO_URL,
            {
                "item_name": name,
                "pageNo": 1,
                "numOfRows": 1,
            },
        )
        items = _walk_items(data)
        if not items:
            data = await self._get(
                ITEM_INFO_URL,
                {
                    "item_ingr_name": name,
                    "pageNo": 1,
                    "numOfRows": 1,
                },
            )
            items = _walk_items(data)
        if not items:
            return None
        first = items[0]
        item = MfdsItem(
            item_seq=_clean(first.get("ITEM_SEQ")),
            item_name=_clean(first.get("ITEM_NAME")),
            ingredients=_clean(first.get("MAIN_ITEM_INGR") or first.get("ITEM_INGR_NAME")),
            efficacy=_clean(first.get("EE_DOC_DATA") or first.get("EE_DOC_ID")),
            usage=_clean(first.get("UD_DOC_DATA") or first.get("UD_DOC_ID")),
            precautions=_clean(first.get("NB_DOC_DATA") or first.get("NB_DOC_ID")),
        )
        _set_item_cache(name, item)
        return item

    async def lookup_dur(self, name: str) -> list[DurItem]:
        data = await self._get(
            DUR_URL,
            {
                "itemName": name,
                "pageNo": 1,
                "numOfRows": 5,
            },
        )
        items = _walk_items(data)
        return [
            DurItem(
                item_name=_clean(it.get("ITEM_NAME")),
                taboo_mix=_clean(it.get("MIX_INGR")),
                prohibit_content=_clean(it.get("PROHBT_CONTENT")),
            )
            for it in items
        ]


def _walk_items(data: dict[str, Any]) -> list[dict[str, Any]]:
    body = (data.get("body") or {}) if isinstance(data, dict) else {}
    if not body:
        body = (((data.get("response") or {}).get("body")) or {}) if isinstance(data, dict) else {}
    items = body.get("items")
    if items is None:
        return []
    if isinstance(items, dict):
        inner = items.get("item")
        if inner is None:
            return []
        if isinstance(inner, dict):
            return [inner]
        if isinstance(inner, list):
            return inner
        return []
    if isinstance(items, list):
        return items
    return []


_ITEM_CACHE: dict[str, MfdsItem | None] = {}


def _cached_item(name: str) -> MfdsItem | None:
    return _ITEM_CACHE.get(name.lower())


def _set_item_cache(name: str, item: MfdsItem | None) -> None:
    if len(_ITEM_CACHE) > 512:
        _ITEM_CACHE.clear()
    _ITEM_CACHE[name.lower()] = item


@lru_cache(maxsize=1)
def get_client() -> MfdsClient:
    return MfdsClient()
