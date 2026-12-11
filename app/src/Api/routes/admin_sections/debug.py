from flask import Blueprint, jsonify, request

from app.src.Config import settings as config

from ...services.admin import run_elevenlabs_connection_test, run_transcription_model_test, run_translation_provider_test
from ...services.admin_auth import get_admin_session

bp = Blueprint("api_admin_debug", __name__)


@bp.post("/api/admin/debug/test-transcription-model")
def admin_test_transcription_model():
    if config.TRANSCRIPTION_LITE:
        return jsonify({"error": "api endpoint not found"}), 404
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
