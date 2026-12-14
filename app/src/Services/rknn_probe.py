import argparse
import ctypes
import fcntl
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_NPU_DEVICE_PATH = "/dev/dri/renderD129"
DEFAULT_DMA_HEAP_PATH = "/dev/dma_heap/system"
DEFAULT_DEVICE_TREE_COMPATIBLE_PATH = "/proc/device-tree/compatible"
DEFAULT_LIBRARY_CANDIDATES = (
    "/usr/lib/aarch64-linux-gnu/librknnrt.so",
    "/lib/librknnrt.so",
    "librknnrt.so",
)

REQUIRED_RKNN_SYMBOLS = (
    "rknn_init",
    "rknn_query",
    "rknn_inputs_set",
    "rknn_run",
    "rknn_outputs_get",
    "rknn_outputs_release",
    "rknn_destroy",
    "rknn_set_core_mask",
)

RKNN_QUERY_SDK_VERSION = 5
RKNN_NPU_CORE_0_1_2 = 7
_VERSION_BYTES_RE = re.compile(rb"librknnrt version:\s*([^\x00\r\n]+)")


class _DrmVersion(ctypes.Structure):
    _fields_ = [
        ("version_major", ctypes.c_int),
        ("version_minor", ctypes.c_int),
        ("version_patchlevel", ctypes.c_int),
        ("name_len", ctypes.c_size_t),
        ("name", ctypes.c_void_p),
        ("date_len", ctypes.c_size_t),
        ("date", ctypes.c_void_p),
        ("desc_len", ctypes.c_size_t),
        ("desc", ctypes.c_void_p),
    ]


class _RknnSdkVersion(ctypes.Structure):
    _fields_ = [
        ("api_version", ctypes.c_char * 256),
        ("drv_version", ctypes.c_char * 256),
    ]


def _drm_ioctl_version_code() -> int:
    # _IOWR('d', 0x00, struct drm_version)
    return (3 << 30) | (ctypes.sizeof(_DrmVersion) << 16) | (ord("d") << 8) | 0x00


def _check_soc_compatible(compatible_path: str) -> Dict[str, Any]:
    path = Path(compatible_path)
    if not path.exists():
        return {"ok": False, "path": compatible_path, "error": f"设备树文件不存在: {compatible_path}"}
    try:
        raw = path.read_bytes()
    except OSError as exc:
        return {"ok": False, "path": compatible_path, "error": f"无法读取设备树: {exc}"}
    entries = [item.decode("utf-8", errors="ignore").strip() for item in raw.split(b"\x00") if item.strip()]
    matched = any("rk3588" in item.lower() for item in entries)
    if not matched:
        return {
            "ok": False,
            "path": compatible_path,
            "compatible": entries,
            "error": f"未检测到 RK3588 设备树标识: {entries}",
        }
    return {"ok": True, "path": compatible_path, "compatible": entries}


def _query_drm_version(fd: int) -> Dict[str, Any]:
    ioctl_code = _drm_ioctl_version_code()
    name_buf = ctypes.create_string_buffer(64)
    date_buf = ctypes.create_string_buffer(64)
    desc_buf = ctypes.create_string_buffer(128)
    ver = _DrmVersion(
        name_len=len(name_buf),
        name=ctypes.addressof(name_buf),
        date_len=len(date_buf),
        date=ctypes.addressof(date_buf),
        desc_len=len(desc_buf),
        desc=ctypes.addressof(desc_buf),
    )
    fcntl.ioctl(fd, ioctl_code, ver, True)
    driver_name = name_buf.value.decode("utf-8", errors="ignore").strip()
    driver_date = date_buf.value.decode("utf-8", errors="ignore").strip()
    driver_desc = desc_buf.value.decode("utf-8", errors="ignore").strip()
    driver_version = f"{ver.version_major}.{ver.version_minor}.{ver.version_patchlevel}"
    return {
        "driver_name": driver_name,
        "driver_version": driver_version,
        "driver_date": driver_date,
        "driver_desc": driver_desc,
    }


def _check_npu_device(device_path: str) -> Dict[str, Any]:
    path = Path(device_path)
    if not path.exists():
        return {"ok": False, "path": device_path, "error": f"NPU 设备节点不存在: {device_path}"}
    fd = None
    try:
        fd = os.open(device_path, os.O_RDWR)
        drm_info = _query_drm_version(fd)
    except OSError as exc:
        return {"ok": False, "path": device_path, "error": f"无法打开或查询 NPU 设备 {device_path}: {exc}"}
    finally:
        if fd is not None:
            os.close(fd)

    if drm_info["driver_name"].lower() != "rknpu":
        return {
            "ok": False,
            "path": device_path,
            **drm_info,
            "error": f"设备节点驱动不是 rknpu，实际为: {drm_info['driver_name'] or 'unknown'}",
        }
    return {"ok": True, "path": device_path, **drm_info}


def _check_dma_heap(dma_heap_path: str) -> Dict[str, Any]:
    path = Path(dma_heap_path)
    if not path.exists():
        return {"ok": False, "path": dma_heap_path, "error": f"DMA heap 节点不存在: {dma_heap_path}"}
    fd = None
    try:
        fd = os.open(dma_heap_path, os.O_RDWR)
    except OSError as exc:
        return {"ok": False, "path": dma_heap_path, "error": f"无权访问 DMA heap {dma_heap_path}: {exc}"}
    finally:
        if fd is not None:
            os.close(fd)
    return {"ok": True, "path": dma_heap_path}


def _extract_library_version_string(library_path: str) -> str:
    path = Path(library_path)
    if not path.is_file():
        return ""
    try:
        match = _VERSION_BYTES_RE.search(path.read_bytes())
    except OSError:
        return ""
    return match.group(1).decode("utf-8", errors="ignore").strip() if match else ""


def _load_rknn_library(explicit_path: str = ""):
    candidates: List[str] = []
    if explicit_path:
        candidates.append(explicit_path)
    else:
        candidates.extend(DEFAULT_LIBRARY_CANDIDATES)

    errors: List[str] = []
    for candidate in candidates:
        try:
            lib = ctypes.CDLL(candidate)
            return candidate, lib, None
        except OSError as exc:
            errors.append(f"{candidate}: {exc}")
    return "", None, "; ".join(errors)


def _check_rknn_library(explicit_path: str = "") -> Dict[str, Any]:
    loaded_path, lib, load_error = _load_rknn_library(explicit_path)
    if lib is None:
        return {"ok": False, "path": explicit_path or DEFAULT_LIBRARY_CANDIDATES[0], "error": f"无法加载 librknnrt.so: {load_error}"}

    missing = [symbol for symbol in REQUIRED_RKNN_SYMBOLS if not hasattr(lib, symbol)]
    if missing:
        return {
            "ok": False,
            "path": loaded_path,
            "missing_symbols": missing,
            "error": f"librknnrt.so 缺少必需符号: {', '.join(missing)}",
        }
    return {
        "ok": True,
        "path": loaded_path,
        "library_version": _extract_library_version_string(loaded_path),
        "symbols_verified": len(REQUIRED_RKNN_SYMBOLS),
        "_lib": lib,
    }


def _run_model_smoke_test(lib: Any, model_path: str) -> Dict[str, Any]:
    path = Path(model_path)
    if not path.is_file():
        return {"ok": False, "path": model_path, "error": f"RKNN 模型文件不存在: {model_path}"}

    model_bytes = path.read_bytes()
    if not model_bytes:
        return {"ok": False, "path": model_path, "error": f"RKNN 模型文件为空: {model_path}"}

    ctx = ctypes.c_uint64(0)
    lib.rknn_init.argtypes = [ctypes.POINTER(ctypes.c_uint64), ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    lib.rknn_init.restype = ctypes.c_int
    lib.rknn_query.argtypes = [ctypes.c_uint64, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    lib.rknn_query.restype = ctypes.c_int
    lib.rknn_set_core_mask.argtypes = [ctypes.c_uint64, ctypes.c_int]
    lib.rknn_set_core_mask.restype = ctypes.c_int
    lib.rknn_destroy.argtypes = [ctypes.c_uint64]
    lib.rknn_destroy.restype = ctypes.c_int

    buf = ctypes.create_string_buffer(model_bytes, len(model_bytes))
    ret = lib.rknn_init(ctypes.byref(ctx), ctypes.cast(buf, ctypes.c_void_p), len(model_bytes), 0, None)
    if ret != 0:
        return {"ok": False, "path": model_path, "error": f"rknn_init 失败，返回码: {ret}"}

    try:
        sdk_ver = _RknnSdkVersion()
        ret_query = lib.rknn_query(ctx, RKNN_QUERY_SDK_VERSION, ctypes.byref(sdk_ver), ctypes.sizeof(sdk_ver))
        if ret_query != 0:
            return {"ok": False, "path": model_path, "error": f"rknn_query(SDK_VERSION) 失败，返回码: {ret_query}"}

        ret_mask = lib.rknn_set_core_mask(ctx, RKNN_NPU_CORE_0_1_2)
        if ret_mask != 0:
            return {"ok": False, "path": model_path, "error": f"rknn_set_core_mask(CORE_0_1_2) 失败，返回码: {ret_mask}"}

        return {
            "ok": True,
            "path": model_path,
            "api_version": sdk_ver.api_version.decode("utf-8", errors="ignore").strip(),
            "drv_version": sdk_ver.drv_version.decode("utf-8", errors="ignore").strip(),
            "core_mask": RKNN_NPU_CORE_0_1_2,
        }
    finally:
        lib.rknn_destroy(ctx)


def probe_rknn_environment(
    *,
    device_path: Optional[str] = None,
    dma_heap_path: Optional[str] = None,
    compatible_path: Optional[str] = None,
    library_path: Optional[str] = None,
    model_path: Optional[str] = None,
) -> Dict[str, Any]:
    resolved_device = str(device_path or os.getenv("RKNN_DEVICE_PATH") or DEFAULT_NPU_DEVICE_PATH).strip()
    resolved_dma = str(dma_heap_path or os.getenv("RKNN_DMA_HEAP_PATH") or DEFAULT_DMA_HEAP_PATH).strip()
    resolved_dt = str(compatible_path or os.getenv("RKNN_DEVICE_TREE_COMPATIBLE_PATH") or DEFAULT_DEVICE_TREE_COMPATIBLE_PATH).strip()
    resolved_lib = str(library_path or os.getenv("RKNN_LIBRARY_PATH") or "").strip()

    checks: Dict[str, Dict[str, Any]] = {
        "soc_compatible": _check_soc_compatible(resolved_dt),
        "npu_device": _check_npu_device(resolved_device),
        "dma_heap": _check_dma_heap(resolved_dma),
        "librknnrt": _check_rknn_library(resolved_lib),
    }

    loaded_lib = checks["librknnrt"].pop("_lib", None)
    if model_path:
        if loaded_lib is None:
            checks["model_smoke"] = {"ok": False, "path": model_path, "error": "librknnrt 未就绪，无法执行模型冒烟测试"}
        else:
            checks["model_smoke"] = _run_model_smoke_test(loaded_lib, model_path)

    errors = [
        f"{name}: {item['error']}"
        for name, item in checks.items()
        if not item.get("ok") and item.get("error")
    ]
    return {
        "ok": all(bool(item.get("ok")) for item in checks.values()),
        "mode": "rknn_npu",
        "fallback_allowed": False,
        "uid": os.getuid(),
        "gid": os.getgid(),
        "groups": os.getgroups(),
        "checks": checks,
        "errors": errors,
    }


def require_rknn_environment(model_path: Optional[str] = None) -> Dict[str, Any]:
    result = probe_rknn_environment(model_path=model_path)
    if not result["ok"]:
        detail = "; ".join(result["errors"]) or "未知 RKNN 环境错误"
        raise RuntimeError(f"RKNN NPU 环境不可用（禁止回退 CPU）: {detail}")
    return result


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="NanoPi M6 RKNN NPU 最小配置自检（快速失败，不回退 CPU）")
    parser.add_argument("--device", default=None, help=f"NPU DRM 节点路径，默认 {DEFAULT_NPU_DEVICE_PATH}")
    parser.add_argument("--dma-heap", default=None, help=f"DMA heap 路径，默认 {DEFAULT_DMA_HEAP_PATH}")
    parser.add_argument("--library", default=None, help="显式指定 librknnrt.so 路径")
    parser.add_argument("--model", default=None, help="可选：指定 .rknn 模型路径以执行真实 rknn_init/query 冒烟")
    args = parser.parse_args(argv)

    result = probe_rknn_environment(
        device_path=args.device,
        dma_heap_path=args.dma_heap,
        library_path=args.library,
        model_path=args.model,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
