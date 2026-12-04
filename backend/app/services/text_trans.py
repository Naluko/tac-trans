from __future__ import annotations

import asyncio
import re
import uuid
from datetime import datetime
from typing import Any

import pyperclip

from app.providers.llm import LlmClient
from app.ws_hub import WsHub

CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_MAX_TEXT_CHARS = 4000


async def _copy_result(text: str) -> dict[str, Any]:
    # 翻译与复制是独立结果，剪贴板被占用时仍应保留译文。
    try:
        await asyncio.to_thread(pyperclip.copy, text)
        return {'copied': True}
    except Exception as exc:
        return {'copied': False, 'copy_error': str(exc) or '剪贴板写入失败'}


class TextTransService:
    def __init__(self, llm: LlmClient, hub: WsHub) -> None:
        self.llm = llm
        self.hub = hub

    async def translate_zh_to_target(
        self,
        text: str,
        style: str = "callout",
        copy_to_clipboard: bool = True,
    ) -> dict[str, Any]:
        text = text.strip()
        if not text:
            raise ValueError("请输入要翻译的内容")
        if len(text) > _MAX_TEXT_CHARS:
            raise ValueError(f"输入文本过长（{len(text)} 字），请控制在 {_MAX_TEXT_CHARS} 字以内")

        res = await self.llm.translate_zh_to_target(text, style=style)
        target_text = res["target_text"]
        copy_result = await _copy_result(target_text) if copy_to_clipboard and target_text else {'copied': False}

        item = {
            "id": uuid.uuid4().hex[:10],
            "ts": datetime.now().strftime("%H:%M:%S"),
            "direction": "zh_to_target",
            "target_lang": res.get("target_lang", "en"),
            "source": res["zh"],
            "translated": target_text,
            "style": style,
            "latency_ms": res["latency_ms"],
            **copy_result,
        }
        self.hub.record_history("quick_text", item)
        await self.hub.broadcast("quick_text_result", item)
        return item

    async def translate_clipboard(self, style: str = "callout") -> dict[str, Any]:
        try:
            raw = (await asyncio.to_thread(pyperclip.paste) or "").strip()
        except Exception as exc:
            raise RuntimeError(f"读取剪贴板失败: {exc}") from exc

        if not raw:
            await self.hub.broadcast("toast", {"level": "info", "message": "剪贴板为空，请先复制文字再按热键。"})
            return {"empty": True}
        if len(raw) > _MAX_TEXT_CHARS:
            raise ValueError(f"剪贴板文本过长（{len(raw)} 字），请控制在 {_MAX_TEXT_CHARS} 字以内")

        if CJK_RE.search(raw):
            item = await self.translate_zh_to_target(raw, style=style, copy_to_clipboard=True)
            lang_name = "俄语" if item.get("target_lang") == "ru" else "英文"
            await self._notify_copy(item, lang_name)
            return item

        res = await self.llm.translate_en_to_zh(raw)
        zh_text = (res.get("zh") or "").strip()
        copy_result = await _copy_result(zh_text) if zh_text else {"copied": False}
        item = {
            "id": uuid.uuid4().hex[:10],
            "ts": datetime.now().strftime("%H:%M:%S"),
            "direction": "foreign_to_zh",
            "source": res["en"],
            "translated": res["zh"],
            "style": "foreign_to_zh",
            "latency_ms": res["latency_ms"],
            **copy_result,
        }
        self.hub.record_history("quick_text", item)
        await self.hub.broadcast("quick_text_result", item)
        await self._notify_copy(item, '中文')
        return item

    async def _notify_copy(self, item: dict[str, Any], language: str) -> None:
        message = (f"已翻成{language}并复制: {item['translated']}" if item['copied']
                   else '翻译成功，剪贴板写入失败。可从历史记录重新复制。')
        await self.hub.broadcast('toast', {'level': 'success' if item['copied'] else 'warn', 'message': message})
