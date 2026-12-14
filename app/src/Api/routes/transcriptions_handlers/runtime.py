from app.src.Config import settings as config
from app.src.Data.transcription_models import get_default_whisper_model_id

from ...services.admin import get_parser_defaults
from ...services.admin.transcription_catalog import list_transcription_models


def build_transcription_runtime_payload():
    defaults = get_parser_defaults() or {}
    installed_models = [
        str(item.get("model_id") or "").strip().lower()
        for item in list_transcription_models()
        if item.get("installed") and str(item.get("model_id") or "").strip()
    ]
    provider = str(defaults.get("translator_provider") or "none").strip().lower()
    model = str(defaults.get("translator_model") or "").strip()
    base_url = str(defaults.get("translator_base_url") or "").strip()
    translation_enabled = provider == "openai_compatible" and bool(model) and bool(base_url)
    if config.TRANSCRIPTION_LITE:
        translation_enabled = translation_enabled and bool(config.TRANSCRIPTION_TRANSLATOR_API_KEY)
    default_model = get_default_whisper_model_id()
    return {
        "ok": True,
        "transcription": {
            "backend": str(defaults.get("transcription_backend") or config.DEFAULT_TRANSCRIPTION_BACKEND).strip().lower(),
            "active_model": str(defaults.get("whisper_model") or default_model).strip().lower(),
            "installed_models": installed_models,
            "elevenlabs_configured": bool(defaults.get("elevenlabs_api_key_configured")),
        },
        "translation": {
            "provider": provider,
            "model": model,
            "base_url": base_url,
            "requires_api_key": config.TRANSCRIPTION_LITE,
            "enabled": translation_enabled,
        },
    }
