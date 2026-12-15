from flask import Blueprint, jsonify, request

from app.src.Config import settings as config
from app.src.Services.rknn_probe import probe_rknn_environment
from app.src.Utils.ffmpeg import get_available_output_codecs

from ...services.admin import run_elevenlabs_connection_test, run_transcription_model_test, run_translation_provider_test
from ...services.admin_auth import get_admin_session

bp = Blueprint("api_admin_debug", __name__)


@bp.post("/api/admin/debug/test-transcription-model")
def admin_test_transcription_model():
    _session, err = get_admin_session(request)
    if err:
        return jsonify({"error": err}), 401
    payload = request.get_json(silent=True) or {}
    mode = payload.get("mode")
    backend = payload.get("backend")
    model_id = payload.get("model_id")
    result = run_transcription_model_test(mode=mode, backend=backend, model_id=model_id)
    status_code = 200 if result.get("ok") else 400
    return jsonify(result), status_code


@bp.post("/api/admin/debug/test-rknn-hardware")
def admin_test_rknn_hardware():
    if not config.TRANSCRIPTION_LITE:
        return jsonify({"error": "api endpoint not found"}), 404
    _session, err = get_admin_session(request)
    if err:
        return jsonify({"error": err}), 401

    rknn = probe_rknn_environment()
    codecs = get_available_output_codecs()
    errors = list(rknn["errors"])
    if not codecs:
        errors.append("未检测到可用的 RKMPP 硬件编码器")
    ok = rknn["ok"] and bool(codecs)
    return jsonify({"ok": ok, "rknn": rknn, "rkmpp_codecs": codecs, "errors": errors}), 200 if ok else 400


@bp.post("/api/admin/debug/test-translation-provider")
def admin_test_translation_provider():
    _session, err = get_admin_session(request)
    if err:
        return jsonify({"error": err}), 401
    result = run_translation_provider_test()
    status_code = 200 if result.get("ok") else 400
    return jsonify(result), status_code


@bp.post("/api/admin/debug/test-elevenlabs")
def admin_test_elevenlabs():
    _session, err = get_admin_session(request)
    if err:
        return jsonify({"error": err}), 401
    result = run_elevenlabs_connection_test()
    status_code = 200 if result.get("ok") else 400
    return jsonify(result), status_code
