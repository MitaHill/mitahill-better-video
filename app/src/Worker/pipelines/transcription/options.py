from app.src.Config import settings as config
from app.src.Data.transcription_models import get_default_whisper_model_id

VALID_TRANSCRIBE_MODES = {"subtitle_zip", "subtitled_video", "subtitle_and_video_zip"}
VALID_SUBTITLE_FORMATS = {"srt", "vtt"}
VALID_TRANSLATOR_PROVIDERS = {"none", "openai_compatible"}
VALID_TRANSLATOR_FALLBACK_MODES = {"model_full_text", "source_text"}
VALID_TRANSCRIPTION_BACKENDS = {"whisper", "elevenlabs"}


def _to_int(value, default=0, min_value=None, max_value=None):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    if min_value is not None:
        parsed = max(min_value, parsed)
    if max_value is not None:
        parsed = min(max_value, parsed)
    return parsed


def _to_float(value, default=0.0, min_value=None, max_value=None):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        parsed = default
    if min_value is not None:
        parsed = max(min_value, parsed)
    if max_value is not None:
        parsed = min(max_value, parsed)
    return parsed


def normalize_transcription_options(raw):
    options = raw or {}
    backend = (options.get("transcription_backend") or config.DEFAULT_TRANSCRIPTION_BACKEND).strip().lower()
    if backend not in VALID_TRANSCRIPTION_BACKENDS:
        backend = "whisper"

    mode = (options.get("transcribe_mode") or "subtitle_zip").strip().lower()
    if config.TRANSCRIPTION_LITE and mode != "subtitle_zip":
        raise ValueError("NanoPi M6 版只支持字幕导出")
    if mode not in VALID_TRANSCRIBE_MODES:
        mode = "subtitle_zip"

    subtitle_format = (options.get("subtitle_format") or "srt").strip().lower()
    if subtitle_format not in VALID_SUBTITLE_FORMATS:
        subtitle_format = "srt"

    default_model = get_default_whisper_model_id()
    whisper_model = (options.get("whisper_model") or default_model).strip().lower() or default_model
    language = (options.get("language") or "auto").strip().lower() or "auto"

    translate_to = (options.get("translate_to") or "").strip()
    provider = (options.get("translator_provider") or config.TRANSCRIPTION_TRANSLATOR_PROVIDER or "none").strip().lower()
    if provider not in VALID_TRANSLATOR_PROVIDERS:
        provider = "none"
    fallback_mode = (options.get("translator_fallback_mode") or "model_full_text").strip().lower()
    if fallback_mode not in VALID_TRANSLATOR_FALLBACK_MODES:
        fallback_mode = "model_full_text"
    translator_prompt = (
        options["translator_prompt"]
        if "translator_prompt" in options
        else config.TRANSCRIPTION_TRANSLATOR_PROMPT
    )
    translator_base_url = (
        options.get("translator_base_url")
        or config.TRANSCRIPTION_TRANSLATOR_BASE_URL
        or ""
    ).strip()

    normalized = {
        "transcription_backend": backend,
        "transcribe_mode": mode,
        "subtitle_format": subtitle_format,
        "whisper_model": whisper_model,
        "language": language,
        "temperature": _to_float(options.get("temperature"), 0.0, min_value=0.0, max_value=1.0),
        "beam_size": _to_int(options.get("beam_size"), 5, min_value=1, max_value=20),
        "best_of": _to_int(options.get("best_of"), 5, min_value=1, max_value=20),
        "prepend_timestamps": False,
        "max_line_chars": _to_int(options.get("max_line_chars"), 42, min_value=0, max_value=200),
        "translate_to": translate_to,
        "translator_provider": provider,
        "translator_base_url": translator_base_url,
        "translator_model": (
            options.get("translator_model")
            or config.TRANSCRIPTION_TRANSLATOR_MODEL
            or ""
        ).strip(),
        "translator_api_key": (
            options.get("translator_api_key")
            or config.TRANSCRIPTION_TRANSLATOR_API_KEY
            or ""
        ).strip(),
        "translator_prompt": str(translator_prompt or "").strip(),
        "translator_fallback_mode": fallback_mode,
        "translator_batch_size": config.TRANSCRIPTION_TRANSLATOR_BATCH_SIZE,
        "translator_concurrency": config.TRANSCRIPTION_TRANSLATOR_CONCURRENCY,
        "generate_bilingual": True,
        "export_json": False,
    }
    if config.TRANSCRIPTION_LITE and translate_to:
        from app.src.Api.services.admin.transcription_config import get_parser_defaults

        defaults = get_parser_defaults()
        if defaults["translator_base_url"] != translator_base_url:
            raise ValueError("翻译服务地址已变更，请重新提交任务")
        if not defaults["translator_api_key"]:
            raise ValueError("请在部署目录的 .env 中设置 DEEPSEEK_API_KEY")
        normalized["translator_api_key"] = defaults["translator_api_key"]
    return normalized
