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

        res = await self.llm.translate_zh_to_target(text, style=style)
        target_text = res["target_text"]
        if copy_to_clipboard and target_text:
            try:
                await asyncio.to_thread(pyperclip.copy, target_text)
            except Exception:
                pass

        item = {
            "id": uuid.uuid4().hex[:10],
            "ts": datetime.now().strftime("%H:%M:%S"),
            "direction": "zh_to_target",
            "target_lang": res.get("target_lang", "en"),
            "source": res["zh"],
            "translated": target_text,
            "style": style,
            "latency_ms": res["latency_ms"],
            "copied": copy_to_clipboard,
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

        if CJK_RE.search(raw):
            item = await self.translate_zh_to_target(raw, style=style, copy_to_clipboard=True)
            lang_name = "俄语" if item.get("target_lang") == "ru" else "英文"
            await self.hub.broadcast(
                "toast",
                {"level": "success", "message": f"已翻成{lang_name}并复制: {item['translated']}"},
            )
            return item

        res = await self.llm.translate_en_to_zh(raw)
        try:
            await asyncio.to_thread(pyperclip.copy, res["zh"])
        except Exception:
            pass
        item = {
            "id": uuid.uuid4().hex[:10],
            "ts": datetime.now().strftime("%H:%M:%S"),
            "direction": "foreign_to_zh",
            "source": res["en"],
            "translated": res["zh"],
            "style": "foreign_to_zh",
            "latency_ms": res["latency_ms"],
            "copied": True,
        }
        self.hub.record_history("quick_text", item)
        await self.hub.broadcast("quick_text_result", item)
        await self.hub.broadcast(
            "toast",
            {"level": "success", "message": f"已翻成中文并复制: {item['translated']}"},
        )
        return item
