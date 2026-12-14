import logging
import os
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from app.src.Config import settings as config

logger = logging.getLogger("UPSCALER")


def _use_rknn_backend() -> bool:
    override = str(os.getenv("BETTERVIDEO_SR_BACKEND") or "").strip().lower()
    if override == "rknn":
        return True
    if override in {"pytorch", "cuda"}:
        return False
    return bool(config.TRANSCRIPTION_LITE)


class Upscaler:
    def __init__(self, model_name, scale, tile, tile_pad, fp16, weights_dir, denoise_strength=None):
        logger.info(f"Initializing model {model_name} (scale: {scale}, fp16: {fp16})")
        self.model_name = model_name
        self.supports_frame_pipeline = _use_rknn_backend()
        if self.supports_frame_pipeline:
            from .rknn_upscaler import RKNNUpscaler

            self.upsampler = RKNNUpscaler(
                model_name=model_name,
                tile_pad=tile_pad if tile_pad and tile_pad >= 8 else 16,
            )
            logger.info("RKNN NPU upscaler loaded and ready: %s", self.upsampler.model_name)
            return

        if model_name == 'real-hat-gan-x4':
            from .hat_adapter import HATUpscaler

            self.upsampler = HATUpscaler(
                weights_dir / 'Real_HAT_GAN_SRx4.pth',
                tile=tile,
                tile_pad=tile_pad,
            )
            logger.info("HAT model loaded and ready.")
            return

        import torch
        from basicsr.archs.rrdbnet_arch import RRDBNet
        from realesrgan import RealESRGANer
        from realesrgan.archs.srvgg_arch import SRVGGNetCompact

        model_scale = 4
        dni_weight = None
        
        # Mapping models
        if model_name == 'realesrgan-x4plus':
            model = RRDBNet(num_in_ch=3, num_out_ch=3, num_feat=64, num_block=23, num_grow_ch=32, scale=4)
            model_path = weights_dir / 'RealESRGAN_x4plus.pth'
        elif model_name == 'realesrgan-x4plus-anime':
            model = RRDBNet(num_in_ch=3, num_out_ch=3, num_feat=64, num_block=6, num_grow_ch=32, scale=4)
            model_path = weights_dir / 'RealESRGAN_x4plus_anime_6B.pth'
        elif model_name == 'realesr-animevideov3':
            model = SRVGGNetCompact(
                num_in_ch=3, num_out_ch=3, num_feat=64, num_conv=16, upscale=4, act_type='prelu'
            )
            model_path = weights_dir / 'realesr-animevideov3.pth'
        elif model_name == 'realesr-general-x4v3':
            model = SRVGGNetCompact(
                num_in_ch=3, num_out_ch=3, num_feat=64, num_conv=32, upscale=4, act_type='prelu'
            )
            model_path = weights_dir / 'realesr-general-x4v3.pth'
            if denoise_strength is None:
                denoise_strength = 0.5
            if denoise_strength != 1:
                wdn_model_path = weights_dir / 'realesr-general-wdn-x4v3.pth'
                if not wdn_model_path.exists():
                    logger.critical(f"[FAILED] Model weight file not found at {wdn_model_path}")
                    raise FileNotFoundError(f"Model weight missing: {wdn_model_path}")
                model_path = [str(model_path), str(wdn_model_path)]
                dni_weight = [denoise_strength, 1 - denoise_strength]
        else:
            logger.critical(f"Unknown model name: {model_name}")
            raise ValueError(f"Unknown model: {model_name}")

        if isinstance(model_path, Path):
            if not model_path.exists():
                logger.critical(f"[FAILED] Model weight file not found at {model_path}")
                raise FileNotFoundError(f"Model weight missing: {model_path}")
            model_path = str(model_path)

        logger.debug(f"Loading weights from {model_path}...")
        self.upsampler = RealESRGANer(
            scale=model_scale,
            model_path=model_path,
            dni_weight=dni_weight,
            model=model,
            tile=tile,
            tile_pad=tile_pad,
            pre_pad=0,
            half=fp16 and torch.cuda.is_available()
        )
        logger.info("Model loaded and ready.")

    def enhance(self, img_ndarray, outscale=2):
        """Enhances image ndarray (BGR)."""
        return self.upsampler.enhance(img_ndarray, outscale=outscale)

    def prepare_input(self, input_path):
        """Decode an RKNN input frame and convert it to RGB."""
        try:
            img_bgr = cv2.imread(str(input_path), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
            if img_bgr is not None:
                return cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB)
        except (cv2.error, OSError) as exc:
            raise RuntimeError(f"Failed to read frame: {input_path}") from exc
        raise RuntimeError(f"Failed to read frame: {input_path}")

    def infer_prepared(self, prepared, outscale):
        """Run RKNN inference on a prepared RGB frame."""
        return self.upsampler.enhance_rgb(prepared, outscale=outscale)

    def save_output(self, output, output_path):
        """Encode an RGB frame and publish it after a successful write."""
        output_path = Path(output_path)
        tmp_path = output_path.with_name(f".{output_path.stem}.tmp{output_path.suffix}")
        try:
            img_bgr = cv2.cvtColor(output, cv2.COLOR_RGB2BGR)
            if not cv2.imwrite(str(tmp_path), img_bgr, [cv2.IMWRITE_JPEG_QUALITY, 95]):
                raise OSError("cv2.imwrite returned False")
            os.replace(tmp_path, output_path)
        except (cv2.error, OSError) as exc:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                logger.warning("Failed to remove temporary frame: %s", tmp_path)
            raise RuntimeError(f"Failed to write frame: {output_path}") from exc

    def enhance_to_file(self, input_path, output_path, outscale=2):
        """Helper to enhance image file to another file directly."""
        if self.supports_frame_pipeline:
            prepared = self.prepare_input(input_path)
            output = self.infer_prepared(prepared, outscale)
            self.save_output(output, output_path)
            return

        try:
            img = Image.open(input_path).convert("RGB")
        except Exception as exc:
            # 这里不能吞掉异常：跳过一帧不写出文件，后续 ffmpeg 合帧
            # 会在缺号处静默停止，产出一个被截断的视频。
            logger.error(f"Failed to read image: {input_path} ({exc})")
            raise RuntimeError(f"Failed to read frame: {input_path}") from exc
        img_bgr = np.array(img)[:, :, ::-1]
        output, _ = self.enhance(img_bgr, outscale=outscale)
        out_rgb = output[:, :, ::-1]
        Image.fromarray(out_rgb).save(output_path)

def build_model(model_name, scale, tile, tile_pad, fp16, weights_dir, denoise_strength=None):
    return Upscaler(model_name, scale, tile, tile_pad, fp16, weights_dir, denoise_strength)
