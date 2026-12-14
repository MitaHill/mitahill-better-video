from app.src.Config import settings as config

WHISPER_MODELS = {
    "tiny.en": {"repository": "Systran/faster-whisper-tiny.en", "vocabulary": "vocabulary.txt", "feature_size": 80},
    "tiny": {"repository": "Systran/faster-whisper-tiny", "vocabulary": "vocabulary.txt", "feature_size": 80},
    "base.en": {"repository": "Systran/faster-whisper-base.en", "vocabulary": "vocabulary.txt", "feature_size": 80},
    "base": {"repository": "Systran/faster-whisper-base", "vocabulary": "vocabulary.txt", "feature_size": 80},
    "small.en": {"repository": "Systran/faster-whisper-small.en", "vocabulary": "vocabulary.txt", "feature_size": 80},
    "small": {"repository": "Systran/faster-whisper-small", "vocabulary": "vocabulary.txt", "feature_size": 80},
    "medium.en": {"repository": "Systran/faster-whisper-medium.en", "vocabulary": "vocabulary.txt", "feature_size": 80},
    "medium": {"repository": "Systran/faster-whisper-medium", "vocabulary": "vocabulary.txt", "feature_size": 80},
    "large-v1": {"repository": "Systran/faster-whisper-large-v1", "vocabulary": "vocabulary.txt", "feature_size": 80},
    "large-v2": {"repository": "Systran/faster-whisper-large-v2", "vocabulary": "vocabulary.txt", "feature_size": 80},
    "large-v3": {"repository": "Systran/faster-whisper-large-v3", "vocabulary": "vocabulary.json", "feature_size": 128},
}

RKNN_WHISPER_MODELS = {
    "large-v3-turbo-q5_0": {"repository": "ggerganov/whisper.cpp", "file": "ggml-large-v3-turbo-q5_0.bin"},
    "large-v3-turbo-q8_0": {"repository": "ggerganov/whisper.cpp", "file": "ggml-large-v3-turbo-q8_0.bin"},
    "small-q5_1": {"repository": "ggerganov/whisper.cpp", "file": "ggml-small-q5_1.bin"},
    "medium-q5_0": {"repository": "ggerganov/whisper.cpp", "file": "ggml-medium-q5_0.bin"},
    "base-q5_1": {"repository": "ggerganov/whisper.cpp", "file": "ggml-base-q5_1.bin"},
}


def get_active_whisper_models():
    return RKNN_WHISPER_MODELS if config.TRANSCRIPTION_LITE else WHISPER_MODELS


def get_default_whisper_model_id() -> str:
    return "large-v3-turbo-q5_0" if config.TRANSCRIPTION_LITE else "large-v3"


def get_whisper_model(model_id):
    return get_active_whisper_models().get(str(model_id or "").strip().lower())
