import hashlib
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

logger = logging.getLogger("RKNN_SR_MODELS")

DEFAULT_RKNN_SR_MODELS_DIR = "/workspace/storage/models/video-rknn"
DEFAULT_HF_ENDPOINT = "https://huggingface.co"

# 固定精选的 RK3588 NPU 视频超分模型（已实机验证 librknnrt 2.3.0 可用）
RKNN_SR_MODELS: Dict[str, Dict[str, Any]] = {
    "realesr-general-x4v3": {
        "model_id": "realesr-general-x4v3",
        "label": "通用高清 FP16（推荐） / realesr-general-x4v3",
        "repository": "ruisv/rcdl-superres",
        "file": "realesr_general_x4v3_128_fp16_rk3588.rknn",
        "sha256": "c722ca1019031fb1c5155204f4b666d49116869a4397951cfa7ba0e9c381330e",
        "scale": 4,
        "tile_size": 128,
        "precision": "fp16",
        "size_mb": 3.5,
    },
    "realesr-general-x4v3-int8": {
        "model_id": "realesr-general-x4v3-int8",
        "label": "通用快速 INT8 / realesr-general-x4v3-int8",
        "repository": "ruisv/rcdl-superres",
        "file": "realesr_general_x4v3_128_i8_rk3588.rknn",
        "sha256": "842f0a1b9fcec63f16167eb587ad44acc189488454e252156eed8d53d96e5caa",
        "scale": 4,
        "tile_size": 128,
        "precision": "int8",
        "size_mb": 1.9,
    },
}

DEFAULT_RKNN_SR_MODEL_ID = "realesr-general-x4v3"


def get_rknn_sr_models_dir(explicit_dir: Optional[Path] = None) -> Path:
    if explicit_dir is not None:
        root = Path(explicit_dir)
    else:
        raw = str(os.getenv("RKNN_SR_MODELS_DIR") or DEFAULT_RKNN_SR_MODELS_DIR).strip()
        root = Path(raw)
    root.mkdir(parents=True, exist_ok=True)
    return root


def get_rknn_sr_model_spec(model_name: str) -> Dict[str, Any]:
    key = str(model_name or DEFAULT_RKNN_SR_MODEL_ID).strip().lower()
    spec = RKNN_SR_MODELS.get(key)
    if not spec:
        supported = ", ".join(RKNN_SR_MODELS.keys())
        raise ValueError(f"Unsupported RKNN super-resolution model: {key} (supported: {supported})")
    return dict(spec)


def list_rknn_sr_models(models_dir: Optional[Path] = None) -> List[Dict[str, Any]]:
    root = get_rknn_sr_models_dir(models_dir)
    items: List[Dict[str, Any]] = []
    for model_id, spec in RKNN_SR_MODELS.items():
        local_path = root / spec["file"]
        items.append(
            {
                **spec,
                "local_path": str(local_path),
                "installed": local_path.is_file() and local_path.stat().st_size > 0,
            }
        )
    return items


def build_hf_download_url(repository: str, filename: str) -> str:
    endpoint = str(os.getenv("HF_ENDPOINT") or DEFAULT_HF_ENDPOINT).strip().rstrip("/")
    return f"{endpoint}/{repository}/resolve/main/{filename}"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _download_with_aria2(url: str, target_tmp: Path) -> bool:
    aria2 = shutil.which("aria2c")
    if not aria2:
        return False
    cmd = [
        aria2,
        "--allow-overwrite=true",
        "--auto-file-renaming=false",
        "--continue=true",
        "--max-connection-per-server=4",
        "--split=4",
        "--min-split-size=1M",
        "--dir",
        str(target_tmp.parent),
        "--out",
        target_tmp.name,
        url,
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=False)
    if proc.returncode == 0 and target_tmp.is_file() and target_tmp.stat().st_size > 0:
        return True
    logger.warning("aria2c download failed (%s): %s", proc.returncode, (proc.stderr or proc.stdout or "").strip()[-200:])
    return False


def _download_with_requests(url: str, target_tmp: Path) -> None:
    with requests.get(url, stream=True, timeout=(15, 120)) as resp:
        resp.raise_for_status()
        with target_tmp.open("wb") as fh:
            for chunk in resp.iter_content(chunk_size=1024 * 256):
                if chunk:
                    fh.write(chunk)


def ensure_rknn_sr_model(model_name: str, *, models_dir: Optional[Path] = None) -> Path:
    """Ensure the requested RKNN super-resolution model is present locally, downloading on demand."""
    spec = get_rknn_sr_model_spec(model_name)
    root = get_rknn_sr_models_dir(models_dir)
    target = root / spec["file"]
    expected_sha = str(spec.get("sha256") or "").strip().lower()

    if target.is_file() and target.stat().st_size > 0:
        if not expected_sha or _sha256_file(target) == expected_sha:
            return target
        logger.warning("RKNN SR model checksum mismatch for %s; re-downloading.", target)
        target.unlink(missing_ok=True)

    url = build_hf_download_url(spec["repository"], spec["file"])
    tmp_path = root / f".{spec['file']}.downloading"
    tmp_path.unlink(missing_ok=True)
    logger.info("Downloading RKNN SR model %s from %s ...", spec["model_id"], url)
    try:
        if not _download_with_aria2(url, tmp_path):
            _download_with_requests(url, tmp_path)
        if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            raise RuntimeError(f"Downloaded RKNN model is empty: {url}")
        if expected_sha:
            actual_sha = _sha256_file(tmp_path)
            if actual_sha != expected_sha:
                raise RuntimeError(
                    f"RKNN model SHA256 mismatch for {spec['file']}: expected {expected_sha}, got {actual_sha}"
                )
        os.replace(tmp_path, target)
        logger.info("RKNN SR model ready: %s (%.2f MB)", target, target.stat().st_size / (1024 * 1024))
        return target
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
