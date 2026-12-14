import io
import json
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from app.src.Config import settings as config
from app.src.Worker.pipelines.transcription import whisper_rknn_engine as rknn_mod
from app.src.Worker.pipelines.transcription.engine import TranscriptionEngine


def _write_dummy_wav(path: Path, duration_sec: float = 2.0):
    rate = 16000
    frames = int(rate * duration_sec)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(b"\x00\x00" * frames)


class _FakePopen:
    def __init__(self, *, stderr_lines, returncode=0, json_payload=None, out_prefix=None):
        self.stderr = io.StringIO("\n".join(stderr_lines) + "\n")
        self.stdout = io.StringIO("")
        self._returncode = returncode
        if json_payload is not None and out_prefix is not None:
            Path(f"{out_prefix}.json").write_text(json.dumps(json_payload), encoding="utf-8")

    def wait(self):
        return self._returncode


class WhisperRknnEngineTests(unittest.TestCase):
    def test_fails_fast_when_rknn_environment_unavailable(self):
        engine = rknn_mod.WhisperRknnEngine(cli_bin="/bin/true", backend_path="/bin/true")
        with patch.object(rknn_mod, "require_rknn_environment", side_effect=RuntimeError("RKNN NPU 环境不可用（禁止回退 CPU）")):
            with self.assertRaisesRegex(RuntimeError, "禁止回退 CPU"):
                engine.transcribe("/tmp/audio.wav", model_name="base-q5_1")

    def test_fails_fast_when_backend_library_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            cli_bin = Path(tmp) / "whisper-cli"
            cli_bin.write_text("#!/bin/sh\n", encoding="utf-8")
            engine = rknn_mod.WhisperRknnEngine(cli_bin=str(cli_bin), backend_path=str(Path(tmp) / "missing.so"))
            with patch.object(rknn_mod, "require_rknn_environment", return_value={"ok": True}):
                with self.assertRaisesRegex(RuntimeError, "未找到 RKNN NPU 后端库"):
                    engine.transcribe("/tmp/audio.wav", model_name="base-q5_1")

    def test_fails_fast_if_whisper_cli_falls_back_to_cpu(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cli_bin = root / "whisper-cli"
            backend_so = root / "libggml-rocket.so"
            cli_bin.write_bytes(b"bin")
            backend_so.write_bytes(b"so")

            model_dir = root / "models" / "base-q5_1"
            model_dir.mkdir(parents=True)
            (model_dir / "ggml-base-q5_1.bin").write_bytes(b"ggml")

            wav_src = root / "sample.wav"
            _write_dummy_wav(wav_src)

            def fake_popen(cmd, **kwargs):
                out_prefix = cmd[cmd.index("-of") + 1]
                return _FakePopen(
                    stderr_lines=[
                        "whisper_init_from_file: loading model on CPU only",
                        "whisper_print_progress_callback: progress = 100%",
                    ],
                    returncode=0,
                    json_payload={"transcription": [{"offsets": {"from": 0, "to": 1000}, "text": "hello"}]},
                    out_prefix=out_prefix,
                )

            engine = rknn_mod.WhisperRknnEngine(cli_bin=str(cli_bin), backend_path=str(backend_so), threads=4)
            with patch.object(rknn_mod, "_WHISPER_ROOT", root / "models"), \
                 patch.object(rknn_mod, "require_rknn_environment", return_value={"ok": True}), \
                 patch.object(rknn_mod, "_ensure_pcm16_wav", return_value=wav_src), \
                 patch.object(rknn_mod.subprocess, "Popen", side_effect=fake_popen):
                with self.assertRaisesRegex(RuntimeError, "RKNN NPU 后端未激活，拒绝回退到 CPU"):
                    engine.transcribe(wav_src, model_name="base-q5_1")

    def test_transcribe_succeeds_with_rknn_npu_backend_and_reports_progress(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cli_bin = root / "whisper-cli"
            backend_so = root / "libggml-rocket.so"
            cli_bin.write_bytes(b"bin")
            backend_so.write_bytes(b"so")

            model_dir = root / "models" / "large-v3-turbo-q5_0"
            model_dir.mkdir(parents=True)
            (model_dir / "ggml-large-v3-turbo-q5_0.bin").write_bytes(b"ggml")

            wav_src = root / "sample.wav"
            _write_dummy_wav(wav_src, duration_sec=4.0)

            captured_env = {}
            captured_cmd = []
            captured_cwd = []

            def fake_popen(cmd, **kwargs):
                captured_cmd.extend(cmd)
                captured_env.update(kwargs.get("env") or {})
                captured_cwd.append(kwargs.get("cwd"))
                out_prefix = cmd[cmd.index("-of") + 1]
                return _FakePopen(
                    stderr_lines=[
                        "load_backend: loaded CPU backend from /usr/local/lib/libggml-cpu.so",
                        "load_backend: loaded ROCKET backend from /usr/local/lib/libggml-rocket.so",
                        "whisper_backend_init: using ROCKET backend",
                        "whisper_print_progress_callback: progress = 50%",
                        "whisper_print_progress_callback: progress = 100%",
                    ],
                    returncode=0,
                    json_payload={
                        "transcription": [
                            {"offsets": {"from": 0, "to": 1800}, "text": " 你好，世界 "},
                            {"offsets": {"from": 1800, "to": 3900}, "text": "RKNN NPU 测试成功"},
                        ]
                    },
                    out_prefix=out_prefix,
                )

            progress_events = []
            engine = rknn_mod.WhisperRknnEngine(cli_bin=str(cli_bin), backend_path=str(backend_so), threads=4)
            with patch.object(rknn_mod, "_WHISPER_ROOT", root / "models"), \
                 patch.object(rknn_mod, "require_rknn_environment", return_value={"ok": True}), \
                 patch.object(rknn_mod, "_ensure_pcm16_wav", return_value=wav_src), \
                 patch.object(rknn_mod.subprocess, "Popen", side_effect=fake_popen):
                result = engine.transcribe(
                    wav_src,
                    model_name="large-v3-turbo-q5_0",
                    language="zh",
                    beam_size=5,
                    best_of=5,
                    progress_callback=lambda done, total: progress_events.append((done, total)),
                )

            self.assertEqual(captured_env.get("GGML_BACKEND_PATH"), str(backend_so))
            self.assertEqual(captured_env.get("ROCKET_QUANT_RESIDENT"), "auto")
            self.assertEqual(captured_cwd, [str(backend_so.parent)])
            self.assertIn("-l", captured_cmd)
            self.assertEqual(captured_cmd[captured_cmd.index("-l") + 1], "zh")
            self.assertEqual(
                result["segments"],
                [
                    {"start": 0.0, "end": 1.8, "text": "你好，世界"},
                    {"start": 1.8, "end": 3.9, "text": "RKNN NPU 测试成功"},
                ],
            )
            self.assertGreaterEqual(len(progress_events), 2)

    def test_large_stdout_does_not_deadlock_stderr_progress_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cli_bin = root / "fake-whisper-cli"
            backend_so = root / "libggml-rocket.so"
            backend_so.write_bytes(b"so")

            cli_bin.write_text(
                f"#!{sys.executable}\n"
                "import json, sys\n"
                "out_prefix = sys.argv[sys.argv.index('-of') + 1]\n"
                "# Write >256KB to stdout (exceeds OS pipe buffer) before stderr finishes\n"
                "sys.stdout.write('A' * (300 * 1024) + '\\n')\n"
                "sys.stdout.flush()\n"
                "sys.stderr.write('whisper_backend_init: using ROCKET backend\\n')\n"
                "sys.stderr.write('whisper_print_progress_callback: progress = 50%\\n')\n"
                "sys.stderr.write('whisper_print_progress_callback: progress = 100%\\n')\n"
                "sys.stderr.flush()\n"
                "with open(out_prefix + '.json', 'w', encoding='utf-8') as f:\n"
                "    json.dump({'transcription': [{'offsets': {'from': 0, 'to': 2000}, 'text': 'long ok'}]}, f)\n",
                encoding="utf-8",
            )
            os.chmod(cli_bin, 0o755)

            model_dir = root / "models" / "base-q5_1"
            model_dir.mkdir(parents=True)
            (model_dir / "ggml-base-q5_1.bin").write_bytes(b"ggml")

            wav_src = root / "sample.wav"
            _write_dummy_wav(wav_src, duration_sec=2.0)

            progress_events = []
            engine = rknn_mod.WhisperRknnEngine(cli_bin=str(cli_bin), backend_path=str(backend_so), threads=2)
            with patch.object(rknn_mod, "_WHISPER_ROOT", root / "models"), \
                 patch.object(rknn_mod, "require_rknn_environment", return_value={"ok": True}), \
                 patch.object(rknn_mod, "_ensure_pcm16_wav", return_value=wav_src):
                result = engine.transcribe(
                    wav_src,
                    model_name="base-q5_1",
                    progress_callback=lambda done, total: progress_events.append((done, total)),
                )

            self.assertEqual(result["segments"], [{"start": 0.0, "end": 2.0, "text": "long ok"}])
            self.assertGreaterEqual(len(progress_events), 2)

    def test_nonzero_exit_falls_back_to_stdout_tail_when_stderr_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cli_bin = root / "fake-whisper-fail"
            backend_so = root / "libggml-rocket.so"
            backend_so.write_bytes(b"so")

            cli_bin.write_text(
                f"#!{sys.executable}\n"
                "import sys\n"
                "sys.stdout.write('fatal stdout detail\\n')\n"
                "sys.exit(2)\n",
                encoding="utf-8",
            )
            os.chmod(cli_bin, 0o755)

            model_dir = root / "models" / "base-q5_1"
            model_dir.mkdir(parents=True)
            (model_dir / "ggml-base-q5_1.bin").write_bytes(b"ggml")

            wav_src = root / "sample.wav"
            _write_dummy_wav(wav_src, duration_sec=1.0)

            engine = rknn_mod.WhisperRknnEngine(cli_bin=str(cli_bin), backend_path=str(backend_so), threads=2)
            with patch.object(rknn_mod, "_WHISPER_ROOT", root / "models"), \
                 patch.object(rknn_mod, "require_rknn_environment", return_value={"ok": True}), \
                 patch.object(rknn_mod, "_ensure_pcm16_wav", return_value=wav_src):
                with self.assertRaisesRegex(RuntimeError, "fatal stdout detail"):
                    engine.transcribe(wav_src, model_name="base-q5_1")

    def test_transcription_engine_routes_whisper_to_rknn_in_m6_mode(self):
        with patch.multiple(config, TRANSCRIPTION_LITE=True, DEFAULT_TRANSCRIPTION_BACKEND="whisper"):
            router = TranscriptionEngine()
            self.assertIsInstance(router.whisper, rknn_mod.WhisperRknnEngine)


if __name__ == "__main__":
    unittest.main()
