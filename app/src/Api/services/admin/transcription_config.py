import copy
from typing import Any, Dict

from app.src.Config import settings as config
from app.src.Data.transcription_languages import (
    TRANSCRIPTION_LANGUAGE_CODES,
    TRANSCRIPTION_TARGET_LANGUAGE_CODES,
)
from app.src.Data.transcription_models import get_default_whisper_model_id
from app.src.Database import transcription_admin as db_transcription

from .transcription_catalog import get_models_for_backend


_VALID_BACKENDS = {"whisper"}
_VALID_TRANSLATORS = {"none", "openai_compatible"}
_VALID_TRANSLATION_FALLBACK_MODES = {"model_full_text", "source_text"}

def default_transcription_config() -> Dict[str, Any]:
    default_model = get_default_whisper_model_id()
    return {
        "version": 2,
        "transcription": {
            "backend": config.DEFAULT_TRANSCRIPTION_BACKEND,
            "active_model": default_model,
            "allowed_models": [default_model],
        },
        "translation": {
            "provider": config.TRANSCRIPTION_TRANSLATOR_PROVIDER or "none",
            "base_url": config.TRANSCRIPTION_TRANSLATOR_BASE_URL,
            "model": config.TRANSCRIPTION_TRANSLATOR_MODEL,
            "api_key": config.TRANSCRIPTION_TRANSLATOR_API_KEY,
            "prompt": config.TRANSCRIPTION_TRANSLATOR_PROMPT,
            "fallback_mode": "model_full_text",
        },
        "elevenlabs": {
            "api_key": config.ELEVENLABS_API_KEY,
        },
        "download": {
            "aria2": {
                "split": 16,
                "max_connection_per_server": 16,
                "proxy": "",
                "max_tries": 10,
                "retry_wait": 2,
                "connect_timeout_sec": 10,
                "timeout_sec": 120,
            }
        },
        "runtime": {
            "startup_self_check_enabled": True,
        },
    }


def _deep_merge(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _normalize_whisper_config(transcription):
    default_model = get_default_whisper_model_id()
    backend = str(transcription.get("backend") or "whisper").strip().lower()
    if backend not in _VALID_BACKENDS:
        backend = "whisper"
    transcription["backend"] = backend
    transcription["active_model"] = str(
        transcription.get("active_model") or default_model
    ).strip().lower()

    backend_supported = get_models_for_backend(backend)
    if transcription["active_model"] not in set(backend_supported):
        transcription["active_model"] = default_model
    transcription["allowed_models"] = list(backend_supported)


def _normalize_config(raw: Dict[str, Any]) -> Dict[str, Any]:
    defaults = default_transcription_config()
    merged = _deep_merge(defaults, raw or {})
    merged["version"] = defaults["version"]

    _normalize_whisper_config(merged["transcription"])

    provider = str(merged["translation"].get("provider") or "none").strip().lower()
    if provider not in _VALID_TRANSLATORS:
        provider = "none"
    merged["translation"]["provider"] = provider
    merged["translation"]["base_url"] = str(merged["translation"].get("base_url") or "").strip()
    merged["translation"]["model"] = str(merged["translation"].get("model") or "").strip()
    merged["translation"]["api_key"] = str(merged["translation"].get("api_key") or "").strip()
    merged["translation"]["prompt"] = str(merged["translation"].get("prompt") or "").strip()
    fallback_mode = str(merged["translation"].get("fallback_mode") or "model_full_text").strip().lower()
    if fallback_mode not in _VALID_TRANSLATION_FALLBACK_MODES:
        fallback_mode = "model_full_text"
    merged["translation"]["fallback_mode"] = fallback_mode
    merged["translation"].pop("timeout_sec", None)

    elevenlabs = merged.get("elevenlabs") or {}
    merged["elevenlabs"] = {
        "api_key": str(elevenlabs.get("api_key") or "").strip(),
    }

    if config.TRANSCRIPTION_LITE:
        merged.pop("runtime", None)

    aria2 = merged["download"].get("aria2") or {}
    try:
        split = int(aria2.get("split") or 16)
    except (TypeError, ValueError):
        split = 16
    try:
        max_conn = int(aria2.get("max_connection_per_server") or 16)
    except (TypeError, ValueError):
        max_conn = 16
    try:
        max_tries = int(aria2.get("max_tries") or 10)
    except (TypeError, ValueError):
        max_tries = 10
    try:
        retry_wait = int(aria2.get("retry_wait") or 2)
    except (TypeError, ValueError):
        retry_wait = 2
    try:
        connect_timeout_sec = int(aria2.get("connect_timeout_sec") or 10)
    except (TypeError, ValueError):
        connect_timeout_sec = 10
    try:
        timeout_sec = int(aria2.get("timeout_sec") or 120)
    except (TypeError, ValueError):
        timeout_sec = 120

    merged["download"]["aria2"] = {
        "split": max(1, min(split, 64)),
        "max_connection_per_server": max(1, min(max_conn, 64)),
        "proxy": str(aria2.get("proxy") or "").strip(),
        "max_tries": max(1, min(max_tries, 100)),
        "retry_wait": max(1, min(retry_wait, 30)),
        "connect_timeout_sec": max(3, min(connect_timeout_sec, 120)),
        "timeout_sec": max(10, min(timeout_sec, 600)),
    }

    if not config.TRANSCRIPTION_LITE:
        merged["runtime"] = {
            "startup_self_check_enabled": True,
        }

    return merged


def get_transcription_config() -> Dict[str, Any]:
    current = db_transcription.get_transcription_config(default_transcription_config)
    # 旧版 M6 没有 runtime 段，服务地址和密钥一直由部署配置接管。首次升级时补回。
    if config.TRANSCRIPTION_LITE and current.get("version") == 1 and "runtime" not in current:
        defaults = default_transcription_config()
        current_for_normalization = _deep_merge(current, {
            "translation": {
                field: defaults["translation"][field] for field in ("provider", "base_url", "model", "api_key")
            },
            "elevenlabs": defaults["elevenlabs"],
        })
    else:
        current_for_normalization = current
    normalized = _normalize_config(current_for_normalization)
    if normalized != current:
        db_transcription.set_transcription_config(normalized)
    return normalized


def update_transcription_config(payload: Dict[str, Any]) -> Dict[str, Any]:
    patch = copy.deepcopy(payload or {})
    elevenlabs = patch.get("elevenlabs")
    if isinstance(elevenlabs, dict):
        clear_api_key = elevenlabs.pop("clear_api_key", False) is True
        if clear_api_key:
            elevenlabs["api_key"] = ""
        elif not str(elevenlabs.get("api_key") or "").strip():
            elevenlabs.pop("api_key", None)

    merged = _deep_merge(get_transcription_config(), patch)
    normalized = _normalize_config(merged)
    db_transcription.set_transcription_config(normalized)
    return normalized


def get_public_transcription_config() -> Dict[str, Any]:
    current = copy.deepcopy(get_transcription_config())
    elevenlabs = current.get("elevenlabs") or {}
    configured = bool(str(elevenlabs.pop("api_key", "") or "").strip())
    elevenlabs["api_key_configured"] = configured
    current["elevenlabs"] = elevenlabs
    if config.TRANSCRIPTION_LITE:
        translation = current["translation"]
        translation["api_key_configured"] = bool(translation.pop("api_key", ""))
    return current


def get_elevenlabs_api_key() -> str:
    current = get_transcription_config()
    return str((current.get("elevenlabs") or {}).get("api_key") or "").strip()


def get_parser_defaults() -> Dict[str, Any]:
    current = get_transcription_config()
    transcription = current.get("transcription") or {}
    translation = current.get("translation") or {}
    translation_api_key = translation.get("api_key")
    elevenlabs_api_key = (current.get("elevenlabs") or {}).get("api_key")
    default_model = get_default_whisper_model_id()
    return {
        "transcription_backend": str(transcription.get("backend") or "whisper").strip().lower(),
        "whisper_model": str(transcription.get("active_model") or default_model).strip().lower(),
        "translator_provider": str(translation.get("provider") or "none").strip().lower(),
        "translator_base_url": str(translation.get("base_url") or "").strip(),
        "translator_model": str(translation.get("model") or "").strip(),
        "translator_api_key": str(translation_api_key or "").strip(),
        "translator_prompt": str(translation.get("prompt") or "").strip(),
        "translator_fallback_mode": str(translation.get("fallback_mode") or "model_full_text").strip().lower(),
        "elevenlabs_api_key_configured": bool(str(elevenlabs_api_key or "").strip()),
    }
