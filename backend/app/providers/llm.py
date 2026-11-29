from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from typing import Any

import httpx

from app.config import ConfigManager, validate_api_base_url
from app.providers.http_client import get_http_client
from app.security import redact_secrets

_RETRYABLE_STATUS = {429, 502, 503, 504}


def _extract_json(text: str) -> dict[str, Any] | None:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _parse_ocr_entries(raw: str, fallback_orig: str = "") -> list[dict[str, str]]:
    """Parse OCR/translation JSON entries, recovering complete objects even if output was truncated."""
    parsed = _extract_json(raw)
    raw_items: list[Any] | None = None
    if parsed and isinstance(parsed.get("entries"), list):
        raw_items = parsed["entries"]
    elif raw:
        recovered: list[dict[str, Any]] = []
        for m in re.finditer(r"\{[^{}]*\}", raw, re.DOTALL):
            try:
                obj = json.loads(m.group(0))
                if isinstance(obj, dict) and (obj.get("zh") or obj.get("orig") or obj.get("en")):
                    recovered.append(obj)
            except Exception:
                continue
        if recovered:
            raw_items = recovered

    entries: list[dict[str, str]] = []
    if raw_items is not None:
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            orig = str(item.get("orig") or item.get("en") or "").strip()
            zh = str(item.get("zh") or "").strip()
            if zh or orig:
                entries.append(
                    {
                        "speaker": str(item.get("speaker") or "").strip(),
                        "orig": orig,
                        "en": orig,
                        "zh": zh,
                    }
                )
    elif raw:
        entries.append({"speaker": "", "orig": fallback_orig, "en": fallback_orig, "zh": raw})
    return entries


class LlmClient:
    def __init__(self, cfg_mgr: ConfigManager) -> None:
        self.cfg_mgr = cfg_mgr

    async def _post_chat(
        self,
        base_url: str,
        api_key: str,
        payload: dict[str, Any],
        timeout: float = 25.0,
    ) -> str:
        if not api_key.strip():
            raise ValueError("尚未配置 API Key，请先在右上角「设置」中填写。")
        url = f"{base_url.rstrip('/')}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key.strip()}",
            "Content-Type": "application/json",
        }
        last_err: Exception | None = None
        client = get_http_client()
        for attempt in range(2):
            try:
                resp = await client.post(url, headers=headers, json=payload, timeout=timeout)
                if resp.status_code in _RETRYABLE_STATUS and attempt == 0:
                    await asyncio.sleep(0.25)
                    continue
                if resp.status_code >= 400:
                    detail = redact_secrets(resp.text[:300])
                    raise RuntimeError(f"API 请求失败 ({resp.status_code}): {detail}")
                try:
                    data = resp.json()
                except ValueError as exc:
                    raise RuntimeError(f"API 返回非 JSON 响应: {redact_secrets(resp.text[:200])}") from exc
                if not isinstance(data, dict):
                    raise RuntimeError("API 返回格式异常")
                choices = data.get("choices") or []
                if not choices:
                    raise RuntimeError("API 返回为空（缺少 choices）")
                msg_obj = choices[0].get("message") if isinstance(choices[0], dict) else None
                content = (msg_obj or {}).get("content", "")
                if isinstance(content, list):
                    parts = [p.get("text", "") for p in content if isinstance(p, dict)]
                    return "".join(parts).strip()
                return str(content or "").strip()
            except httpx.HTTPError as exc:
                last_err = exc
                if attempt == 0:
                    await asyncio.sleep(0.2)
                    continue
                raise RuntimeError(f"网络请求连接失败: {exc}") from exc
        raise RuntimeError(f"API 请求失败: {last_err}")

    async def test_connection(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        def_url, def_key, def_model = self.cfg_mgr.resolve_llm()
        use_url = validate_api_base_url(base_url) if (base_url and base_url.strip()) else def_url
        use_key = api_key.strip() if (api_key and api_key.strip()) else def_key
        use_model = model.strip() if (model and model.strip()) else def_model
        reply = await self._post_chat(
            use_url,
            use_key,
            {
                "model": use_model,
                "messages": [{"role": "user", "content": "Reply with OK only."}],
                "max_tokens": 16,
                "temperature": 0,
            },
            timeout=15.0,
        )
        ms = int((time.perf_counter() - t0) * 1000)
        return {"ok": True, "model": use_model, "latency_ms": ms, "reply": reply[:60]}

    async def translate_screenshot(
        self,
        image_bytes: bytes,
        mode: str = "chat",
        mime: str = "image/jpeg",
        seen_texts: list[str] | None = None,
    ) -> dict[str, Any]:
        """Use a Vision LLM to OCR + translate game UI/chat screenshot in one step."""
        t0 = time.perf_counter()
        base_url, api_key, model = self.cfg_mgr.resolve_vlm()
        game_name, glossary = self.cfg_mgr.get_glossary()
        b64 = base64.b64encode(image_bytes).decode("ascii")

        if mode == "chat":
            instruction = (
                f"你是一个专精「{game_name}」的实时游戏聊天翻译助手，同时精通英语与俄语（西里尔字母）。\n"
                "请识别截图中清晰可见的所有外语聊天消息（包括纯英语、纯俄语、以及英俄混杂语句）或系统提示，逐条完整翻译为地道、简短的中文玩家用语。\n"
                f"常见术语参考：{glossary}\n"
                "严格要求：\n"
                "1. 必须逐行覆盖截图中所有新出现的英语、俄语及英俄混杂聊天内容，严禁漏译其中任何一行或任何一种语言。\n"
                "2. 忽略无意义的画面噪点、血量/弹药数字或无法辨认的残影。\n"
                "3. 如果用户提供了“已翻译过的历史消息列表”，请跳过这些已经出现过的消息，只输出新出现的消息。\n"
                "4. JSON 中的 \"orig\" 字段必须【原样保留原始语种文字】（俄语必须保留俄语西里尔字母，英语保留英语，英俄混杂保持原样，绝对禁止把俄语改写或翻译成英文）。\n"
                "5. 如果没有任何新的有效外语消息（或只有中文/已翻译消息），返回 {\"entries\": []}。\n"
                "6. 严格输出 JSON，不要输出多余解释，格式：\n"
                "{\"entries\": [{\"speaker\": \"玩家名或空字符串\", \"orig\": \"原语种原文(保留俄语/英语原样)\", \"zh\": \"地道中文翻译\"}]}"
            )
        else:
            instruction = (
                f"你是一个专精「{game_name}」的实时游戏画面翻译助手，同时精通英语与俄语（西里尔字母）。\n"
                "用户框选了游戏屏幕的一个区域（可能是菜单、装备属性、任务说明、弹窗或聊天记录）。\n"
                f"常见术语参考：{glossary}\n"
                "请识别区域内所有有意义的英语、俄语及英俄混杂文字并全部翻译成清晰易懂的简体中文，严禁遗漏部分文本。\n"
                "注意：JSON 中的 \"orig\" 字段必须原样保留原语种文字（俄语保留西里尔字母，绝对禁止将俄语转成英文）。\n"
                "严格输出 JSON，不要输出多余解释，格式：\n"
                "{\"entries\": [{\"speaker\": \"标题或留空\", \"orig\": \"原语种原文\", \"zh\": \"中文翻译\"}]}"
            )

        user_text = "请识别并翻译这张游戏截图中的所有外语内容（包括英语、俄语及英俄混杂）。"
        if mode == "chat" and seen_texts:
            recent_lines = "\n".join(f"- {s}" for s in seen_texts[-12:])
            user_text = (
                "请识别并翻译截图中所有【新出现】的英语、俄语及英俄混杂聊天消息。"
                "以下消息之前已翻译过，请跳过不要重复输出（若无新消息请返回 {\"entries\": []}）：\n"
                f"{recent_lines}"
            )

        raw = await self._post_chat(
            base_url,
            api_key,
            {
                "model": model,
                "temperature": 0.1,
                "max_tokens": 1500,
                "messages": [
                    {
                        "role": "system",
                        "content": instruction,
                    },
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": user_text},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:{mime};base64,{b64}"},
                            },
                        ],
                    },
                ],
            },
            timeout=30.0,
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)
        entries = _parse_ocr_entries(raw)

        return {
            "entries": entries,
            "latency_ms": latency_ms,
            "model": model,
        }

    async def translate_chat_lines(self, lines: list[str]) -> dict[str, Any]:
        """Ultra-fast, low-cost text-only translation for pre-OCR'd & pre-deduplicated game lines."""
        t0 = time.perf_counter()
        base_url, api_key, model = self.cfg_mgr.resolve_llm()
        game_name, glossary = self.cfg_mgr.get_glossary()

        sys_prompt = (
            f"你是一个专精「{game_name}」的实时游戏聊天翻译助手，同时精通英语与俄语（西里尔字母）。\n"
            "用户会提供通过本地 OCR 从游戏画面提取出的外语文本行（可能包含纯英语、纯俄语或同一行内英俄混杂，并带有玩家名前缀或轻微同形字识别偏差）。\n"
            f"常见术语参考：{glossary}\n"
            "严格要求：\n"
            "1. 每一条有效输入行都必须逐条翻译输出，严禁只翻译英语漏掉俄语、或只翻译其中一部分。\n"
            "2. 自动忽略纯乱码、纯数字或不是外语消息的噪点行。\n"
            "3. 结合游戏语境修正轻微 OCR 拼写/同形字偏差（如俄语中的拉丁字母误认或反之），并翻译为地道、简短的中文玩家用语。\n"
            "4. JSON 中的 \"orig\" 字段必须【保留原语种原文】（俄语保留西里尔字母，英语保留英语，英俄混杂保持原样，绝对禁止把俄语翻译或改写成英文）。\n"
            "5. 如果没有任何需要翻译的有效外语消息，返回 {\"entries\": []}。\n"
            "6. 严格输出 JSON，不要输出多余解释，格式：\n"
            "{\"entries\": [{\"speaker\": \"玩家名或空字符串\", \"orig\": \"整理后的原语种原文(保留俄语/英语)\", \"zh\": \"地道中文翻译\"}]}"
        )
        numbered = "\n".join(f"{idx + 1}. {line}" for idx, line in enumerate(lines))
        raw = await self._post_chat(
            base_url,
            api_key,
            {
                "model": model,
                "temperature": 0.1,
                "max_tokens": 1500,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": numbered},
                ],
            },
            timeout=20.0,
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)
        entries = _parse_ocr_entries(raw, fallback_orig=" / ".join(lines))

        return {
            "entries": entries,
            "latency_ms": latency_ms,
            "model": f"local-ocr + {model}",
        }

    async def translate_en_to_zh(self, text: str) -> dict[str, Any]:
        t0 = time.perf_counter()
        base_url, api_key, model = self.cfg_mgr.resolve_llm()
        game_name, glossary = self.cfg_mgr.get_glossary()
        sys_prompt = (
            f"你是「{game_name}」实时语音同声传译。把队友的英语或俄语口语/报点直接翻译成极简、地道的中文玩家用语。\n"
            f"黑话参考：{glossary}\n"
            "规则：只输出最终中文译文，不要加引号、括号解释或多余前缀。"
        )
        zh = await self._post_chat(
            base_url,
            api_key,
            {
                "model": model,
                "temperature": 0.1,
                "max_tokens": 1024,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": text},
                ],
            },
            timeout=15.0,
        )
        return {
            "en": text.strip(),
            "zh": zh.strip(),
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "model": model,
        }

    async def translate_zh_to_target(
        self,
        text: str,
        style: str = "callout",
        target_lang: str | None = None,
    ) -> dict[str, Any]:
        t0 = time.perf_counter()
        base_url, api_key, model = self.cfg_mgr.resolve_llm()
        game_name, glossary = self.cfg_mgr.get_glossary()
        lang = target_lang or self.cfg_mgr.config.target_language

        if lang == "ru":
            style_guide = {
                "callout": "极简、干脆、地道的 FPS 俄语语音报点（像俄服玩家开麦一样短促有力，常用 танк/верт/ресни/фоб 等）",
                "casual": "轻松自然的俄语游戏玩家日常口语聊天",
                "friendly": "礼貌友善、鼓励队友的俄语玩家口语",
            }.get(style, "简短地道的 FPS 游戏俄语")
            lang_label = "俄语"
        else:
            style_guide = {
                "callout": "极简、干脆、地道的 FPS 语音报点英语（尽量控制在 3~12 个词，像北美高玩开麦一样短促有力）",
                "casual": "轻松自然的老外游戏玩家日常聊天英语，口语化不书面",
                "friendly": "礼貌友善、鼓励队友的欧美玩家英语",
            }.get(style, "简短地道的 FPS 游戏英语")
            lang_label = "英文"

        sys_prompt = (
            f"你是「{game_name}」双语战术翻译助手。\n"
            f"请把玩家的中文意思翻译为：{style_guide}。\n"
            f"黑话参考：{glossary}\n"
            f"严格要求：只输出最终{lang_label}句子，不要加引号、不要解释、不要双语对照。"
        )
        out = await self._post_chat(
            base_url,
            api_key,
            {
                "model": model,
                "temperature": 0.25,
                "max_tokens": 1024,
                "messages": [
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": text},
                ],
            },
            timeout=15.0,
        )
        out = out.strip().strip('"').strip("'")
        return {
            "zh": text.strip(),
            "target_text": out,
            "target_lang": lang,
            "style": style,
            "latency_ms": int((time.perf_counter() - t0) * 1000),
            "model": model,
        }

    async def audio_chat_translate(
        self,
        wav_bytes: bytes,
        direction: str = "en_to_zh",
        style: str = "callout",
    ) -> dict[str, Any]:
        """End-to-end audio understanding + translation via multimodal chat completions (e.g. Qwen-Omni)."""
        t0 = time.perf_counter()
        base_url, api_key, model, _ = self.cfg_mgr.resolve_stt()
        game_name, glossary = self.cfg_mgr.get_glossary()
        b64 = base64.b64encode(wav_bytes).decode("ascii")

        if direction == "en_to_zh":
            prompt = (
                f"你是「{game_name}」实时语音翻译。请听这段游戏语音（可能含枪声背景噪）。\n"
                f"常见术语：{glossary}\n"
                "如果音频里只有游戏音效/枪声/杂音而没有清晰人声，严格返回 {\"empty\": true}。\n"
                "如果有人说话，请转写原文并翻译成简短地道中文玩家报点，严格输出 JSON：\n"
                "{\"empty\": false, \"original\": \"英文或俄语原话\", \"translated\": \"地道中文翻译\"}"
            )
        else:
            lang = self.cfg_mgr.config.target_language
            if lang == "ru":
                style_desc = "简短有力的FPS俄语报点" if style == "callout" else "自然口语化的游戏俄语"
                lang_label = "地道俄语"
            else:
                style_desc = "简短有力的FPS英文报点" if style == "callout" else "自然口语化的游戏英语"
                lang_label = "地道英文"
            prompt = (
                f"你是「{game_name}」实时语音翻译。请听这段玩家说的中文语音。\n"
                f"常见术语：{glossary}\n"
                "如果只有杂音没有清晰人声，严格返回 {\"empty\": true}。\n"
                f"否则转写中文原文并翻译为{style_desc}，严格输出 JSON：\n"
                f"{{\"empty\": false, \"original\": \"中文原话\", \"translated\": \"{lang_label}\"}}"
            )

        raw = await self._post_chat(
            base_url,
            api_key,
            {
                "model": model,
                "temperature": 0.1,
                "max_tokens": 260,
                "messages": [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "input_audio",
                                "input_audio": {
                                    "data": f"data:audio/wav;base64,{b64}",
                                    "format": "wav",
                                },
                            },
                            {"type": "text", "text": prompt},
                        ],
                    }
                ],
            },
            timeout=25.0,
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)
        parsed = _extract_json(raw)
        if not parsed:
            return {
                "empty": not bool(raw.strip()),
                "original": "",
                "translated": raw.strip(),
                "latency_ms": latency_ms,
                "model": model,
            }
        return {
            "empty": bool(parsed.get("empty", False)),
            "original": str(parsed.get("original") or "").strip(),
            "translated": str(parsed.get("translated") or "").strip(),
            "latency_ms": latency_ms,
            "model": model,
        }
