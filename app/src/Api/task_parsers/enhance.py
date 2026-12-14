from app.src.Config import settings as config
from app.src.Utils.ffmpeg import normalize_output_codec

from .common import bool_from_form, int_from_form, float_from_form


def parse_enhance_task_params(form):
    default_model = "realesr-general-x4v3" if config.TRANSCRIPTION_LITE else "realesrgan-x4plus"
    parsed = {
        "task_category": "enhance",
        "input_type": form.get("input_type", "Video"),
        "model_name": form.get("model_name", default_model),
        "upscale": int_from_form(form, "upscale", config.DEFAULT_SMART_UPSCALE_FACTOR),
        "tile": int_from_form(form, "tile", 128 if config.TRANSCRIPTION_LITE else config.DEFAULT_SMART_TILE_SIZE),
        "denoise_strength": float_from_form(form, "denoise_strength", 0.5),
        "keep_audio": True,
        "crf": int_from_form(form, "crf", 18),
        "output_codec": normalize_output_codec(form.get("output_codec", "h264")),
        "tile_pad": int_from_form(form, "tile_pad", config.DEFAULT_TILE_PADDING),
        "fp16": bool_from_form(form, "fp16", config.DEFAULT_FP16),
    }
    return parsed
