import json
import logging
import os
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path
from typing import Dict

import requests

from app.src.Config import settings as config

from .transcription_catalog import get_model_entry, get_storage_roots

logger = logging.getLogger("ADMIN_MODEL_CHECKS")


def _speed_grade(latency_sec: float) -> str:
    if latency_sec <= 3.0:
        return "很快"
    if latency_sec <= 10.0:
        return "正常"
    if latency_sec <= 30.0:
        return "较慢"
    return "很慢"


def _extract_error_detail(resp) -> str:
    try:
        payload = resp.json() or {}
    except Exception:
        return (resp.text or "").strip()[:180]
    error = payload.get("error")
    if isinstance(error, dict):
        message = str(error.get("message") or "").strip()
        if message:
            return message
    return str(error or "").strip() or (resp.text or "").strip()[:180]


def verify_model_files(model_entry: Dict) -> Dict:
    backend = str(model_entry.get("backend") or "").strip().lower()

    if backend == "whisper":
        model_id = str(model_entry.get("model_id") or "").strip()
        local_path = Path(model_entry.get("local_path") or "")
        required_files = [str(name or "").strip() for name in model_entry.get("required_files") or []]
        missing_files = [name for name in required_files if not (local_path / name).is_file()]
        passed = bool(required_files) and not missing_files
        return {
            "ok": passed,
            "checks": [
                {
                    "name": "files",
                    "status": "passed" if passed else "failed",
                    "file": str(local_path),
                    "message": (
                        "模型必要文件齐全"
                        if passed
                        else f"模型文件缺失: {', '.join(missing_files) or '未提供必要文件'}"
                    ),
                }
            ],
            "model_id": model_id,
        }

    return {
        "ok": False,
        "checks": [
            {
                "name": "files",
                "status": "failed",
                "message": f"不支持的后端: {backend}",
            }
        ],
    }


def _build_silent_wav() -> Path:
    fd, tmp_name = tempfile.mkstemp(prefix="transcribe_warmup_", suffix=".wav")
    path = Path(tmp_name)
    os.close(fd)
    sample_rate = 16000
    duration_sec = 5
    frame_count = sample_rate * duration_sec
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * frame_count)
    return path


def _warmup_transcription_model(model_entry: Dict) -> Dict:
    backend = str(model_entry.get("backend") or "").strip().lower()
    model_id = str(model_entry.get("model_id") or "").strip()
    local_path = Path(model_entry.get("local_path") or "")
    started = time.time()

    wav_path = _build_silent_wav()
    model = None
    device = "rknn_npu" if config.TRANSCRIPTION_LITE else ""
    fp16 = False
    try:
        if backend != "whisper":
            raise RuntimeError(f"Unsupported backend: {backend}")

        if config.TRANSCRIPTION_LITE:
            from app.src.Worker.pipelines.transcription.whisper_rknn_engine import WhisperRknnEngine

            WhisperRknnEngine().transcribe(
                wav_path,
                backend="whisper",
                model_name=model_id,
                language="en",
                beam_size=1,
                best_of=1,
            )
        else:
            import torch

            device = "cuda" if torch.cuda.is_available() else ""
            if not device:
                raise RuntimeError("CUDA not available. NVIDIA GPU required for transcription.")

            from app.src.Worker.pipelines.transcription.whisper_engine import load_whisper_model

            fp16 = True
            model = load_whisper_model(local_path, model_id)
            segments, _info = model.transcribe(str(wav_path), beam_size=1, language="en")
            list(segments)

        elapsed = time.time() - started
        return {
            "ok": True,
            "backend": backend,
            "model_id": model_id,
            "device": device,
            "fp16": fp16,
            "elapsed_sec": round(elapsed, 3),
            "message": "热身成功，模型可调用",
        }
    except Exception as exc:
        elapsed = time.time() - started
        logger.error("Warmup failed for %s/%s: %s", backend, model_id, exc)
        return {
            "ok": False,
            "backend": backend,
            "model_id": model_id,
            "device": device,
            "fp16": locals().get("fp16", False),
            "elapsed_sec": round(elapsed, 3),
            "message": str(exc),
        }
    finally:
        try:
            del model
        except Exception:
            pass
        try:
            wav_path.unlink(missing_ok=True)
        except Exception:
            pass


def warmup_transcription_model(model_entry: Dict) -> Dict:
    """Run the model warmup outside the Flask process."""
    command = [
        sys.executable,
        "-m",
        "app.src.Api.services.admin.model_check_entrypoint",
        json.dumps(model_entry, ensure_ascii=False),
    ]
    try:
        result = subprocess.run(command, text=True, capture_output=True, timeout=180, check=False)
    except subprocess.TimeoutExpired:
        logger.error("Warmup subprocess timed out after 180 seconds")
        return {"ok": False, "message": "模型热身超时"}

    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if result.returncode == 0 and lines:
        try:
            return json.loads(lines[-1])
        except json.JSONDecodeError:
            pass
    detail = (result.stderr or result.stdout or "").strip()
    logger.error("Warmup subprocess failed: %s", detail)
    return {"ok": False, "message": detail or f"模型热身子进程失败，退出码: {result.returncode}"}


def test_translation_provider(translation_config: Dict) -> Dict:
    provider = str(translation_config.get("provider") or "none").strip().lower()
    base_url = str(translation_config.get("base_url") or "").strip().rstrip("/")
    model = str(translation_config.get("model") or "").strip()
    api_key = str(translation_config.get("api_key") or "").strip()

    if provider == "none":
        return {"ok": False, "provider": provider, "error": "翻译提供器未启用"}
    if provider != "openai_compatible":
        return {"ok": False, "provider": provider, "error": f"不支持的翻译提供器: {provider}"}
    if not base_url:
        return {"ok": False, "provider": provider, "error": "未配置翻译服务地址"}
    if not model:
        return {"ok": False, "provider": provider, "error": "未配置翻译模型名"}

    return _test_openai_compatible(
        base_url=base_url,
        model=model,
        api_key=api_key,
        timeout_sec=30.0,
    )


def _normalize_openai_base_url(base_url: str) -> str:
    raw = str(base_url or "").strip().rstrip("/")
    if raw.endswith("/responses"):
        raw = raw[: -len("/responses")]
    if raw.endswith("/chat/completions"):
        raw = raw[: -len("/chat/completions")]
    return raw


def _test_openai_compatible(base_url: str, model: str, api_key: str, timeout_sec: float) -> Dict:
    endpoint = _normalize_openai_base_url(base_url)
    endpoint = endpoint if endpoint.endswith("/chat/completions") else f"{endpoint}/chat/completions"

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    started = time.time()
    try:
        resp = requests.post(
            endpoint,
            headers=headers,
            json={
                "model": model,
                "messages": [{"role": "user", "content": "Hello.What's Your Name"}],
                "temperature": 0.2,
                "stream": False,
            },
            timeout=timeout_sec,
        )
        if resp.status_code >= 400:
            detail = _extract_error_detail(resp)
            mapping = {
                401: "Token 无效或未授权",
                403: "权限不足",
                404: "接口或模型不存在",
                429: "触发限流",
                500: "服务端内部错误",
                502: "上游网关错误",
                503: "服务暂不可用",
                504: "网关超时",
            }
            reason = mapping.get(resp.status_code, f"HTTP {resp.status_code}")
            return {
                "ok": False,
                "provider": "openai_compatible",
                "error": reason,
                "http_status": resp.status_code,
                "detail": detail,
            }

        payload = resp.json() or {}
        choices = payload.get("choices") or []
        content = ""
        if choices:
            content = str(((choices[0] or {}).get("message") or {}).get("content") or "").strip()
        latency = time.time() - started
        return {
            "ok": True,
            "provider": "openai_compatible",
            "elapsed_sec": round(latency, 3),
            "speed_grade": _speed_grade(latency),
            "reply_preview": content[:120],
        }
    except requests.Timeout:
        return {
            "ok": False,
            "provider": "openai_compatible",
            "error": f"请求超时（>{timeout_sec:.0f}s）",
        }
    except requests.ConnectionError as exc:
        return {
            "ok": False,
            "provider": "openai_compatible",
            "error": f"连接已重置或不可达: {exc}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "provider": "openai_compatible",
            "error": f"调用失败: {exc}",
        }


def resolve_model_entry(backend: str, model_id: str) -> Dict:
    entry = get_model_entry(backend, model_id)
    if not entry:
        raise ValueError(f"Unknown model: backend={backend}, model_id={model_id}")
    return entry
