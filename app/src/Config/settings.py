import os
import subprocess
import sys
import logging
import platform
import hashlib
import yaml
from pathlib import Path
from app.src.Utils.ffmpeg import get_available_output_codecs
from dotenv import load_dotenv
from app.src.Utils.client_ip import parse_trusted_proxies

LOG_FORMAT = "[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s"
logger = logging.getLogger("CONFIG")

# --- .env Loading (python-dotenv) ---
ROOT_DIR = Path(__file__).resolve().parents[3]
env_path = ROOT_DIR / "config/.env"
if env_path.exists():
    logger.info("Loading configuration from %s", env_path)
    load_dotenv(dotenv_path=env_path, override=False)
else:
    logger.warning("No .env file found at %s", env_path)

# --- System Information Collection (DEBUG) ---
def log_system_info():
    logger.debug("-" * 60)
    logger.debug("SYSTEM INFORMATION GATHERING")
    logger.debug(f"OS: {platform.system()} {platform.release()} ({platform.version()})")
    logger.debug(f"Architecture: {platform.machine()}")
    logger.debug(f"Hostname: {platform.node()}")
    logger.debug(f"Python Version: {sys.version}")
    
    # CPU Info
    try:
        if platform.system() == "Linux":
            cpu_info = ""
            with open("/proc/cpuinfo", "r", encoding="utf-8", errors="ignore") as f:
                for line in f:
                    if line.lower().startswith("model name"):
                        cpu_info = line.split(":", 1)[1].strip()
                        break
            logger.debug(f"CPU: {cpu_info}")
        logger.debug(f"CPU Cores: {os.cpu_count()}")
    except: pass

    # Memory Info
    try:
        if platform.system() == "Linux":
            mem_info = subprocess.check_output(["free", "-h"]).decode()
            logger.debug(f"Memory Status:\n{mem_info}")
    except: pass

    # GPU Info (Detailed)
    try:
        gpu_info = subprocess.check_output(["nvidia-smi", "--query-gpu=name,driver_version,pcie.link.gen.max,vbios_version", "--format=csv,noheader"]).decode().strip()
        logger.debug(f"GPU Details: {gpu_info}")
    except:
        logger.debug("GPU Details: nvidia-smi failed to retrieve extended info.")
    logger.debug("-" * 60)

# --- Model SHA256 Verification ---
def verify_models():
    sha_file = ROOT_DIR / "app/src/Data/models_sha256.yaml"
    weights_dir = Path("/workspace/app/models/video")
    
    if not sha_file.exists():
        logger.critical(f"[FAILED] SHA256 verification file missing: {sha_file}")
        sys.exit(1)
        
    try:
        with open(sha_file, "r") as f:
            data = yaml.safe_load(f)
            expected_hashes = data.get("models", {})
    except Exception as e:
        logger.critical(f"[FAILED] Failed to read SHA256 YAML: {e}")
        sys.exit(1)

    logger.info("Starting mandatory model integrity check...")
    for model_name, expected_sha in expected_hashes.items():
        model_path = weights_dir / model_name
        if not model_path.exists():
            logger.critical(f"[FAILED] Model file missing: {model_path}")
            sys.exit(1)
            
        logger.debug(f"Verifying {model_name}...")
        sha256_hash = hashlib.sha256()
        with open(model_path, "rb") as f:
            for byte_block in iter(lambda: f.read(4096), b""):
                sha256_hash.update(byte_block)
        
        actual_sha = sha256_hash.hexdigest()
        if actual_sha != expected_sha:
            logger.critical(f"[FAILED] SHA256 mismatch for {model_name}!")
            logger.critical(f"Expected: {expected_sha}")
            logger.critical(f"Actual:   {actual_sha}")
            sys.exit(1)
    
    logger.info("[SUCCESS] All model files verified (SHA256 matched).")

# --- Fail-Fast Configuration Loading ---

def get_env_bool(key, default):
    val = os.getenv(key, str(default)).lower()
    return val in ("true", "1", "yes", "on")

def get_env_int(key, default):
    val = os.getenv(key)
    if val is None: return default
    try: return int(val)
    except ValueError:
        logger.critical(f"[FAILED] Invalid integer for {key}: '{val}'")
        sys.exit(1)

def get_env_float(key, default):
    val = os.getenv(key)
    if val is None: return default
    try: return float(val)
    except ValueError:
        logger.critical(f"[FAILED] Invalid float for {key}: '{val}'")
        sys.exit(1)

def get_env_preview_stride(key, default):
    val = os.getenv(key)
    if val is None:
        return default
    lowered = val.strip().lower()
    if lowered in ("false", "0", "off", "no"):
        return None
    if lowered in ("true", "on", "yes"):
        return default
    try:
        parsed = int(lowered)
        if parsed <= 0:
            logger.critical(f"[FAILED] Invalid integer for {key}: '{val}'")
            sys.exit(1)
        return parsed
    except ValueError:
        logger.critical(f"[FAILED] Invalid integer for {key}: '{val}'")
        sys.exit(1)

# --- Configuration Mapping ---
try:
    TRANSCRIPTION_LITE = get_env_bool("BETTERVIDEO_TRANSCRIPTION_LITE", False)
    DEFAULT_TRANSCRIPTION_BACKEND = "whisper"
    DEFAULT_WHISPER_MODEL = "large-v3-turbo-q5_0" if TRANSCRIPTION_LITE else "large-v3"
    WHISPER_CPP_BIN = os.getenv("WHISPER_CPP_BIN", "/usr/local/bin/whisper-cli").strip()
    WHISPER_RKNN_BACKEND_PATH = os.getenv("WHISPER_RKNN_BACKEND_PATH", "/usr/local/lib/libggml-rocket.so").strip()
    WHISPER_CPP_THREADS = max(1, min(8, get_env_int("WHISPER_CPP_THREADS", 4)))
    SERVER_PORT = get_env_int("BETTERVIDEO_PORT", 8501) if TRANSCRIPTION_LITE else 8501
    TASK_TTL_HOURS = get_env_float("TASK_TTL_HOURS", 12.0)
    DEFAULT_UPSCALE_FACTOR = get_env_int("DEFAULT_UPSCALE_FACTOR", 0)
    DEFAULT_MODEL_NAME = os.getenv(
        "DEFAULT_MODEL_NAME",
        "realesr-general-x4v3" if TRANSCRIPTION_LITE else "realesrgan-x4plus",
    )
    DEFAULT_TILE_PADDING = get_env_int("DEFAULT_TILE_PADDING", 16 if TRANSCRIPTION_LITE else 10)
    DEFAULT_FP16 = get_env_bool("DEFAULT_FP16", True)
    DEFAULT_CRF = get_env_int("DEFAULT_CRF", 18)
    DEFAULT_KEEP_AUDIO = get_env_bool("DEFAULT_KEEP_AUDIO", True)
    SEGMENT_TIME_SECONDS = get_env_int("SEGMENT_TIME_SECONDS", 60 if TRANSCRIPTION_LITE else 300)
    PROGRESS_FLUSH_SECONDS = get_env_float("PROGRESS_FLUSH_SECONDS", 3.0)
    EVENT_FLUSH_SECONDS = get_env_float("EVENT_FLUSH_SECONDS", PROGRESS_FLUSH_SECONDS)
    PREVIEW_EVERY_N_FRAMES = get_env_preview_stride("PREVIEW_EVERY_N_FRAMES", 5)
    ENABLE_AUDIO_ENHANCEMENT = get_env_bool("ENABLE_AUDIO_ENHANCEMENT", False)
    PRE_DENOISE_MODE = os.getenv("PRE_DENOISE_MODE", "off")
    FFMPEG_USE_GPU = not TRANSCRIPTION_LITE and get_env_bool("FFMPEG_USE_GPU", True)
    EVENTS_ENDPOINT = os.getenv("EVENTS_ENDPOINT", f"http://127.0.0.1:{SERVER_PORT}/api/events")
    FALLBACK_VRAM_GB = get_env_float("FALLBACK_VRAM_GB", 4.0)
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
    ADMIN_INITIAL_PASSWORD = os.getenv("ADMIN_INITIAL_PASSWORD", "kindmita")
    ADMIN_SESSION_TTL_HOURS = get_env_float("ADMIN_SESSION_TTL_HOURS", 24.0)
    REAL_IP_TRUSTED_PROXIES_RAW = os.getenv(
        "REAL_IP_TRUSTED_PROXIES",
        "127.0.0.1/32,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16,fc00::/7",
    )
    REAL_IP_TRUSTED_PROXIES = parse_trusted_proxies(REAL_IP_TRUSTED_PROXIES_RAW)
    EVENTS_SHARED_TOKEN = os.getenv("EVENTS_SHARED_TOKEN", "")
    ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "").strip()
    TRANSCRIPTION_TRANSLATOR_PROVIDER = os.getenv("TRANSCRIPTION_TRANSLATOR_PROVIDER", "none").strip().lower()
    TRANSCRIPTION_TRANSLATOR_BASE_URL = os.getenv("TRANSCRIPTION_TRANSLATOR_BASE_URL", "").strip()
    TRANSCRIPTION_TRANSLATOR_MODEL = os.getenv("TRANSCRIPTION_TRANSLATOR_MODEL", "").strip()
    TRANSCRIPTION_TRANSLATOR_API_KEY = os.getenv("TRANSCRIPTION_TRANSLATOR_API_KEY", "").strip()
    TRANSCRIPTION_TRANSLATOR_BATCH_SIZE = max(1, min(50, get_env_int("TRANSCRIPTION_TRANSLATOR_BATCH_SIZE", 20)))
    TRANSCRIPTION_TRANSLATOR_CONCURRENCY = max(1, min(16, get_env_int("TRANSCRIPTION_TRANSLATOR_CONCURRENCY", 4)))
    TRANSCRIPTION_TRANSLATOR_PROMPT = os.getenv(
        "TRANSCRIPTION_TRANSLATOR_PROMPT",
        "\n".join([
            "Translate to {{target_language}}.",
            "Keep original line breaks and segment boundaries.",
            "Do not add explanations or notes.",
            "Place the translation in a code block; do not add explanations. For example: ```Translation```",
        ]),
    ).strip()
except Exception as e:
    logger.critical(f"[FAILED] Configuration error: {e}")
    sys.exit(1)

def get_gpu_memory_gb():
    try:
        cmd = ["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, check=True)
        mem_mb = float(result.stdout.strip().split('\n')[0])
        gb = mem_mb / 1024.0
        return gb
    except Exception as e:
        logger.error("-" * 60)
        logger.critical("[FAILED] NVIDIA GPU NOT DETECTED OR DRIVER ERROR!")
        logger.critical(f"Detailed Error: {e}")
        logger.error("-" * 60)
        sys.exit(1)

def get_smart_tile_size(vram=None):
    if vram is None:
        vram = get_gpu_memory_gb()
    if vram < 4:
        res = 128
    elif vram < 6:
        res = 256
    elif vram < 10:
        res = 400
    else:
        res = 512
    return res, vram

def get_smart_upscale_factor(vram):
    if DEFAULT_UPSCALE_FACTOR > 0:
        return DEFAULT_UPSCALE_FACTOR, "env"
    if vram < 6:
        return 2, "auto"
    if vram < 10:
        return 3, "auto"
    return 4, "auto"

def resolve_default_tile_size(vram=None):
    env_tile = get_env_int("DEFAULT_TILE_SIZE", 0)
    if env_tile > 0:
        return env_tile, None
    smart_tile, vram = get_smart_tile_size(vram)
    return smart_tile, vram

# --- Execution Lifecycle ---
_initialized = False
_init_info = None
DEFAULT_SMART_TILE_SIZE = 512
DEFAULT_SMART_UPSCALE_FACTOR = 2

def initialize_context():
    global _initialized, DEFAULT_SMART_TILE_SIZE, DEFAULT_SMART_UPSCALE_FACTOR, _init_info
    if _initialized: return
    
    if TRANSCRIPTION_LITE:
        for executable in ("ffmpeg", "ffprobe"):
            try:
                subprocess.run([executable, "-version"], check=True, capture_output=True)
            except (OSError, subprocess.CalledProcessError) as exc:
                logger.critical("NanoPi M6 版需要可执行的 %s: %s", executable, exc)
                sys.exit(1)
        DEFAULT_SMART_TILE_SIZE = 128
        DEFAULT_SMART_UPSCALE_FACTOR = 4
        _init_info = {
            "edition": "nanopi-m6",
            "gpu_name": "RK3588S NPU",
            "tile_size": DEFAULT_SMART_TILE_SIZE,
            "vram_gb": None,
            "source": "rknn",
            "upscale": DEFAULT_SMART_UPSCALE_FACTOR,
            "upscale_source": "rknn",
            "enhance_output_codecs": get_available_output_codecs(),
        }
        _initialized = True
        return _init_info

    log_system_info()
    try:
        gpu_result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except Exception as e:
        logger.critical(f"[FAILED] NVIDIA GPU not detected via nvidia-smi: {e}")
        sys.exit(1)
    gpu_name = (gpu_result.stdout or "").strip().splitlines()[0] if gpu_result.stdout else ""
    if not gpu_name:
        logger.critical("[FAILED] NVIDIA GPU not detected via nvidia-smi.")
        sys.exit(1)
    logger.info(f"NVIDIA GPU detected: {gpu_name}")
    verify_models()
    vram = get_gpu_memory_gb()
    DEFAULT_SMART_TILE_SIZE, tile_vram = resolve_default_tile_size(vram)
    DEFAULT_SMART_UPSCALE_FACTOR, upscale_source = get_smart_upscale_factor(vram)
    source = "env" if tile_vram is None else "auto"
    logger.info("Tile Size: %s (%s by VRAM %.2f GB)", DEFAULT_SMART_TILE_SIZE, source, vram)
    logger.info("Upscale Factor: %sx (%s)", DEFAULT_SMART_UPSCALE_FACTOR, upscale_source)
    logger.info(f"Application context initialized. Smart Tile Size: {DEFAULT_SMART_TILE_SIZE}")
    _initialized = True
    _init_info = {
        "gpu_name": gpu_name,
        "tile_size": DEFAULT_SMART_TILE_SIZE,
        "vram_gb": vram,
        "source": source,
        "upscale": DEFAULT_SMART_UPSCALE_FACTOR,
        "upscale_source": upscale_source,
        "enhance_output_codecs": get_available_output_codecs(),
    }
    return _init_info

def get_init_info():
    return _init_info or {
        "gpu_name": "",
        "tile_size": DEFAULT_SMART_TILE_SIZE,
        "vram_gb": None,
        "source": "unknown",
        "upscale": DEFAULT_SMART_UPSCALE_FACTOR,
        "upscale_source": "unknown",
        "enhance_output_codecs": get_available_output_codecs(),
    }

if __name__ == "__main__":
    initialize_context()
