"""豆包 ASR 与 TTS 统一鉴权头（仅支持新版 API Key / X-Api-Key）。"""


from app.security import validate_header_secret


def doubao_auth_headers(token: str) -> dict[str, str]:
    clean_token = validate_header_secret(token or "")
    if not clean_token:
        raise ValueError("豆包语音鉴权密钥为空")
    return {"X-Api-Key": clean_token}
