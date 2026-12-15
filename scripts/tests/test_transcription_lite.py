import io
import json
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from app.src.Api.app_factory import create_app
from app.src.Api.routes.admin_sections import debug
from app.src.Api.services.admin import debug_tools, model_checks, transcription_config
from app.src.Api.services.admin.transcription_catalog import build_whisper_model_entry, list_transcription_models
from app.src.Api.task_parsers.transcription import parse_transcription_task_params
from app.src.Config import settings as config
from app.src.Database import core as db
from app.src.Database import transcription_admin
from app.src.Worker.pipelines.transcription import io_ops as transcription_io
from app.src.Worker.pipelines.transcription import pipeline as transcription_pipeline
from app.src.Worker.pipelines.transcription.options import normalize_transcription_options


class TranscriptionLiteTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.multiple(
            config,
            TRANSCRIPTION_LITE=True,
            DEFAULT_TRANSCRIPTION_BACKEND="whisper",
            DEFAULT_WHISPER_MODEL="large-v3-turbo-q5_0",
            ELEVENLABS_API_KEY="",
        ))
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(db, "DB_PATH", self.root / "tasks.db"))
        db.init_db()
        self.client = create_app().test_client()

    def test_default_backend_is_whisper_and_five_quantized_models_are_listed(self):
        runtime = self.client.get("/api/transcriptions/runtime-config").json
        self.assertEqual(runtime["transcription"]["backend"], "whisper")
        self.assertEqual(runtime["transcription"]["active_model"], "large-v3-turbo-q5_0")

        catalog = list_transcription_models()
        model_ids = [item["model_id"] for item in catalog]
        self.assertEqual(
            model_ids,
            [
                "large-v3-turbo-q5_0",
                "large-v3-turbo-q8_0",
                "small-q5_1",
                "medium-q5_0",
                "base-q5_1",
            ],
        )
        for item in catalog:
            self.assertEqual(item["engine"], "whisper-rknn")
            self.assertEqual(len(item["required_files"]), 1)
            self.assertTrue(item["required_files"][0].endswith(".bin"))

    def test_transcription_routes_and_modes_in_lite_edition(self):
        for fields, error in (
            ({"transcription_backend": "whisper", "whisper_model": "large-v3-turbo-q5_0"}, "Whisper 模型尚未安装"),
            ({"transcription_backend": "elevenlabs"}, "请先在管理中心"),
        ):
            with self.subTest(fields=fields):
                response = self.client.post("/api/transcriptions", data=fields)
                self.assertEqual(response.status_code, 400)
                self.assertIn(error, response.json["error"])

        for mode in ("subtitle_zip", "subtitled_video", "subtitle_and_video_zip"):
            with self.subTest(transcribe_mode=mode):
                normalized = normalize_transcription_options({"transcribe_mode": mode})
                self.assertEqual(normalized["transcribe_mode"], mode)
                response = self.client.post(
                    "/api/transcriptions",
                    data={
                        "transcribe_mode": mode,
                        "transcription_backend": "whisper",
                        "whisper_model": "large-v3-turbo-q5_0",
                    },
                )
                self.assertEqual(response.status_code, 400)
                self.assertIn("Whisper 模型尚未安装", response.json["error"])

        # 视频超分接口与免密管理页已对 NanoPi M6 开放
        self.assertEqual(self.client.post("/api/tasks").status_code, 400)
        self.assertEqual(self.client.post("/api/tasks/batch").status_code, 400)
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 200)
        self.assertEqual(self.client.get("/api/admin/session").json["auth_required"], False)

    def test_transcription_chain_route_validates_steps_before_allocating_tasks(self):
        for final_step, error in (
            ({"category": "convert"}, "NanoPi M6 版只支持"),
            ({"category": "transcribe", "params": {"transcription_backend": "unknown"}}, "不支持的转录引擎"),
            ({"category": "transcribe"}, "Whisper 模型尚未安装"),
            ({"category": "transcribe", "params": {"transcription_backend": "elevenlabs"}}, "请先在管理中心"),
        ):
            with self.subTest(final_step=final_step):
                response = self.client.post("/api/chains", data={
                    "file": (io.BytesIO(b"video"), "source.mp4"),
                    "steps": json.dumps([{"category": "enhance"}, final_step]),
                })
                self.assertEqual(response.status_code, 400)
                self.assertIn(error, response.json["error"])

        self.client.put("/api/admin/config/transcription-sources", json={
            "elevenlabs": {"api_key": "fixture-key"}, "translation": {"provider": "none"},
        })
        response = self.client.post("/api/chains", data={
            "file": (io.BytesIO(b"video"), "source.mp4"),
            "steps": json.dumps([
                {"category": "enhance"},
                {"category": "transcribe", "params": {
                    "transcription_backend": "elevenlabs", "translate_to": "zh",
                }},
            ]),
        })
        self.assertEqual(response.status_code, 400)
        self.assertIn("配置可用翻译提供器", response.json["error"])
        self.assertEqual(db.get_unfinished_tasks(), [])

    def test_dag_applies_lite_guards_to_each_root(self):
        self.client.put("/api/admin/config/transcription-sources", json={
            "elevenlabs": {"api_key": "fixture-key"}, "translation": {"provider": "none"},
        })
        for node, error in (
            ({"category": "convert"}, "NanoPi M6 版只支持"),
            ({"category": "transcribe", "params": {"transcription_backend": "unknown"}}, "不支持的转录引擎"),
            ({"category": "transcribe"}, "Whisper 模型尚未安装"),
            ({"category": "transcribe", "params": {
                "transcription_backend": "elevenlabs", "translate_to": "zh",
            }}, "配置可用翻译提供器"),
        ):
            with self.subTest(node=node):
                response = self.client.post("/api/chains", data={
                    "file": (io.BytesIO(b"source"), "source.mp4"),
                    "graph": json.dumps({
                        "nodes": [
                            {"id": "first", "category": "transcribe", "params": {"transcription_backend": "elevenlabs"}},
                            {"id": "second", **node},
                        ],
                        "edges": [{"source": "input", "target": node_id} for node_id in ("first", "second")],
                    }),
                })
                self.assertEqual(response.status_code, 400, response.json)
                self.assertIn("second", response.json["error"])
                self.assertIn(error, response.json["error"])
        self.assertEqual(db.get_unfinished_tasks(), [])

    def test_saved_config_overrides_env_and_supports_keyless_translation(self):
        with patch.multiple(
            config,
            TRANSCRIPTION_TRANSLATOR_PROVIDER="openai_compatible",
            TRANSCRIPTION_TRANSLATOR_BASE_URL="https://translation.example.com",
            TRANSCRIPTION_TRANSLATOR_MODEL="deepseek-flash",
            TRANSCRIPTION_TRANSLATOR_API_KEY="env-translation-key",
            ELEVENLABS_API_KEY="env-scribe-key",
        ):
            endpoint = "/api/admin/config/transcription-sources"
            public = self.client.get(endpoint).json
            for section in ("translation", "elevenlabs"):
                self.assertTrue(public[section]["api_key_configured"])
                self.assertNotIn("api_key", public[section])
            original_task = parse_transcription_task_params({"translate_to": "zh"})
            self.assertEqual(normalize_transcription_options(original_task)["translator_api_key"], "env-translation-key")
            self.assertEqual(transcription_config.get_elevenlabs_api_key(), "env-scribe-key")

            base_url = "http://ollama:11434/v1"
            response = self.client.put(endpoint, json={
                "translation": {"base_url": base_url, "model": "qwen", "api_key": ""},
                "elevenlabs": {"api_key": "saved-scribe-key"},
            })
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.json["config"]["translation"]["api_key_configured"])
            self.assertEqual(transcription_config.get_elevenlabs_api_key(), "saved-scribe-key")
            runtime = self.client.get("/api/transcriptions/runtime-config").json
            self.assertEqual(runtime["translation"]["base_url"], base_url)
            self.assertTrue(runtime["translation"]["enabled"])
            self.assertFalse(runtime["translation"]["requires_api_key"])
            self.assertTrue(runtime["transcription"]["elevenlabs_configured"])

            task_params = parse_transcription_task_params({"translate_to": "zh"})
            self.assertNotIn("translator_api_key", task_params)
            self.assertEqual(task_params["whisper_model"], "large-v3-turbo-q5_0")
            self.assertEqual(normalize_transcription_options(task_params)["translator_api_key"], "")
            with self.assertRaisesRegex(ValueError, "翻译服务地址已变更"):
                normalize_transcription_options(original_task)
            with patch.object(model_checks, "_test_openai_compatible", return_value={"ok": True}) as translate:
                self.assertEqual(self.client.post("/api/admin/debug/test-translation-provider").status_code, 200)
                self.assertEqual(translate.call_args.kwargs["api_key"], "")
                self.assertEqual(translate.call_args.kwargs["base_url"], base_url)
            with patch("app.src.Worker.pipelines.transcription.scribe_engine.test_connection", return_value={"ok": True}) as scribe:
                self.assertEqual(self.client.post("/api/admin/debug/test-elevenlabs").status_code, 200)
                scribe.assert_called_once_with("saved-scribe-key")

            response = self.client.put(endpoint, json={"translation": {"api_key": "saved-translation-key"}})
            self.assertTrue(response.json["config"]["translation"]["api_key_configured"])
            self.assertNotIn("api_key", response.json["config"]["translation"])
            self.assertEqual(normalize_transcription_options(task_params)["translator_api_key"], "saved-translation-key")

            response = self.client.put(endpoint, json={"elevenlabs": {"clear_api_key": True}})
            self.assertFalse(response.json["config"]["elevenlabs"]["api_key_configured"])
            self.assertEqual(transcription_config.get_elevenlabs_api_key(), "")
            runtime = self.client.get("/api/transcriptions/runtime-config").json
            self.assertFalse(runtime["transcription"]["elevenlabs_configured"])

    def test_legacy_lite_config_seeds_env_keys_once(self):
        old = transcription_config.default_transcription_config()
        old["version"] = 1
        old.pop("runtime")
        old["translation"].update({"api_key": "", "base_url": "https://old.example", "prompt": "保留提示词"})
        old["elevenlabs"]["api_key"] = ""
        transcription_admin.set_transcription_config(old)

        with patch.multiple(config, TRANSCRIPTION_TRANSLATOR_BASE_URL="https://new.example",
                            TRANSCRIPTION_TRANSLATOR_API_KEY="translation-key", ELEVENLABS_API_KEY="scribe-key"):
            current = transcription_config.get_transcription_config()
            self.assertEqual(current["translation"]["api_key"], "translation-key")
            self.assertEqual(current["translation"]["base_url"], "https://new.example")
            self.assertEqual(current["translation"]["prompt"], "保留提示词")
            self.assertEqual(current["elevenlabs"]["api_key"], "scribe-key")
            self.client.put("/api/admin/config/transcription-sources", json={
                "translation": {"api_key": ""}, "elevenlabs": {"clear_api_key": True},
            })
            self.assertEqual(transcription_config.get_parser_defaults()["translator_api_key"], "")
            self.assertEqual(transcription_config.get_elevenlabs_api_key(), "")

    def test_model_debug_defaults_to_rknn_model_and_warms_up(self):
        model_id = "large-v3-turbo-q5_0"
        entry = build_whisper_model_entry(model_id)
        entry["local_path"] = str(self.root)
        for name in entry["required_files"]:
            (self.root / name).touch()
        with (
            patch.object(debug_tools, "get_transcription_config", return_value={}),
            patch.object(debug_tools, "resolve_model_entry", return_value=entry) as resolve,
            patch.object(debug_tools, "warmup_transcription_model", side_effect=model_checks._warmup_transcription_model),
            patch("app.src.Worker.pipelines.transcription.whisper_rknn_engine.WhisperRknnEngine.transcribe") as transcribe,
        ):
            response = self.client.post("/api/admin/debug/test-transcription-model")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["model_id"], model_id)
        self.assertEqual(response.json["steps"][-1]["device"], "rknn_npu")
        resolve.assert_called_once_with("whisper", model_id)
        self.assertEqual(transcribe.call_args.kwargs["model_name"], model_id)

    def test_hardware_debug_returns_both_probe_results_and_is_lite_only(self):
        endpoint = "/api/admin/debug/test-rknn-hardware"
        npu = {"ok": True, "checks": {"npu_device": {"ok": True}}, "errors": []}
        with patch.object(debug, "probe_rknn_environment", return_value=npu) as probe, \
                patch.object(debug, "get_available_output_codecs", return_value=["h264", "h265"]) as codecs:
            response = self.client.post(endpoint)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json["rknn"], npu)
            self.assertEqual(response.json["rkmpp_codecs"], ["h264", "h265"])
            codecs.return_value = []
            response = self.client.post(endpoint)
            self.assertEqual(response.status_code, 400)
            self.assertIn("RKMPP", response.json["errors"][0])
            probe.return_value = {"ok": False, "checks": {}, "errors": ["NPU 设备节点不存在"]}
            codecs.return_value = ["h264"]
            response = self.client.post(endpoint)
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json["errors"], ["NPU 设备节点不存在"])
            self.assertEqual(response.json["rkmpp_codecs"], ["h264"])
            with patch.object(config, "TRANSCRIPTION_LITE", False):
                self.assertEqual(self.client.post(endpoint).status_code, 404)


class _FakeTranslator:
    label = "fake-translator"

    def prepare_for_task(self):
        return None

    def on_task_end(self):
        return None


class TranscriptionLitePackagingTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(db, "DB_PATH", self.root / "tasks.db"))
        db.init_db()
        stack.enter_context(patch.multiple(
            config,
            TRANSCRIPTION_LITE=True,
            DEFAULT_TRANSCRIPTION_BACKEND="whisper",
            DEFAULT_WHISPER_MODEL="large-v3-turbo-q5_0",
            TRANSCRIPTION_TRANSLATOR_PROVIDER="openai_compatible",
            TRANSCRIPTION_TRANSLATOR_BASE_URL="https://translation.example.com",
            TRANSCRIPTION_TRANSLATOR_MODEL="deepseek-chat",
            TRANSCRIPTION_TRANSLATOR_API_KEY="fixture-key",
        ))
        self.fake_segments = [
            {"start": 0.0, "end": 1.0, "text": "Hello world."},
            {"start": 1.0, "end": 2.0, "text": "Testing subtitle packaging."},
        ]
        self.fake_translated_segments = [
            {"start": 0.0, "end": 1.0, "text": "你好，世界。"},
            {"start": 1.0, "end": 2.0, "text": "测试字幕打包。"},
        ]

    def _ffmpeg(self, *args):
        subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *map(str, args)],
            capture_output=True,
            text=True,
            check=True,
        )

    def _make_video(self, name="sample.mp4"):
        path = self.root / name
        self._ffmpeg(
            "-f", "lavfi", "-i", "color=c=black:s=160x120:r=10:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=2",
            "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-shortest", path,
        )
        return path

    def _make_audio(self, name="sample.wav"):
        path = self.root / name
        self._ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-ar", "16000", "-ac", "1", path)
        return path

    def _probe_subtitle_streams(self, media_path):
        proc = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "s",
                "-show_entries", "stream=codec_name:stream_disposition=default:stream_tags=title,handler_name",
                "-of", "json",
                str(media_path),
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout).get("streams", [])

    @staticmethod
    def _stream_label(stream):
        tags = stream.get("tags") or {}
        return tags.get("title") or tags.get("handler_name") or ""

    def _run_pipeline(self, task_id, media_paths, *, transcribe_mode, subtitle_format="srt", translate_to=""):
        storage_root = self.root / "storage"
        real_path = Path

        def _redirect_workspace_path(*args):
            p = real_path(*args)
            s = str(p)
            if s.startswith("/workspace/storage"):
                rel = s[len("/workspace/storage"):].lstrip("/")
                return storage_root / rel if rel else storage_root
            return p

        params = {
            "task_category": "transcribe",
            "transcription_backend": "whisper",
            "whisper_model": "large-v3-turbo-q5_0",
            "transcribe_mode": transcribe_mode,
            "subtitle_format": subtitle_format,
            "translate_to": translate_to,
            "translator_provider": "openai_compatible" if translate_to else "none",
            "translator_base_url": "https://translation.example.com" if translate_to else "",
            "translator_model": "deepseek-chat" if translate_to else "",
            "media_files": [
                {"filename": p.name, "upload_path": str(p)}
                for p in media_paths
            ],
        }
        task = {"task_id": task_id, "task_params": json.dumps(params)}
        recorded = {}

        def _record_result(_tid, result_path):
            recorded["result_path"] = Path(result_path)

        with (
            patch.object(transcription_pipeline, "Path", side_effect=_redirect_workspace_path),
            patch.object(transcription_io, "Path", side_effect=_redirect_workspace_path),
            patch.object(transcription_pipeline.ENGINE, "transcribe", return_value={"segments": self.fake_segments}),
            patch.object(transcription_pipeline.ENGINE, "finalize_task"),
            patch.object(transcription_pipeline, "create_translator", return_value=_FakeTranslator()),
            patch.object(transcription_pipeline, "translate_segments", return_value=self.fake_translated_segments),
            patch.object(transcription_pipeline, "emit_progress"),
            patch.object(transcription_pipeline, "send_event"),
            patch.object(transcription_pipeline.db, "update_task_result", side_effect=_record_result),
            patch.object(transcription_pipeline.db, "update_task_status"),
        ):
            transcription_pipeline.process_transcription_task(task)

        return recorded["result_path"]

    def test_subtitle_zip_outputs_subtitles_texts_and_meta_in_zip(self):
        video = self._make_video("clip1.mp4")
        result = self._run_pipeline("t_sub_zip", [video], transcribe_mode="subtitle_zip")
        self.assertEqual(result.suffix, ".zip")
        with zipfile.ZipFile(result) as zf:
            names = zf.namelist()
        self.assertTrue(any(n.endswith("/subtitles/original.srt") for n in names), names)
        self.assertTrue(any(n.endswith("/texts/original.txt") for n in names), names)
        self.assertTrue(any(n.endswith("/meta.json") for n in names), names)
        self.assertFalse(any(n.endswith(".mp4") for n in names), names)

    def test_subtitle_zip_with_translation_includes_bilingual_and_translated_texts(self):
        video = self._make_video("clip_tr.mp4")
        result = self._run_pipeline("t_sub_tr", [video], transcribe_mode="subtitle_zip", translate_to="zh")
        self.assertEqual(result.suffix, ".zip")
        with zipfile.ZipFile(result) as zf:
            names = zf.namelist()
        for expected in (
            "/subtitles/original.srt",
            "/subtitles/translated.srt",
            "/subtitles/bilingual.srt",
            "/texts/original.txt",
            "/texts/translated.txt",
            "/meta.json",
        ):
            self.assertTrue(any(n.endswith(expected) for n in names), f"missing {expected} in {names}")

    def test_subtitled_video_single_returns_mp4_with_embedded_soft_subtitles(self):
        video = self._make_video("single_embed.mp4")
        result = self._run_pipeline("t_vid_single", [video], transcribe_mode="subtitled_video")
        self.assertEqual(result.suffix, ".mp4")
        streams = self._probe_subtitle_streams(result)
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0]["codec_name"], "mov_text")
        self.assertEqual(self._stream_label(streams[0]), "原文字幕")
        self.assertEqual(streams[0]["disposition"]["default"], 1)

    def test_subtitled_video_with_translation_embeds_three_subtitle_tracks(self):
        video = self._make_video("single_embed_tr.mp4")
        result = self._run_pipeline("t_vid_tr", [video], transcribe_mode="subtitled_video", translate_to="zh")
        self.assertEqual(result.suffix, ".mp4")
        streams = self._probe_subtitle_streams(result)
        self.assertEqual(len(streams), 3)
        self.assertEqual([s["codec_name"] for s in streams], ["mov_text", "mov_text", "mov_text"])
        self.assertEqual([self._stream_label(s) for s in streams], ["原文字幕", "译文字幕", "双语字幕"])
        self.assertEqual([s["disposition"]["default"] for s in streams], [0, 1, 0])

    def test_subtitled_video_audio_only_falls_back_to_subtitle_zip(self):
        audio = self._make_audio("only_audio.wav")
        result = self._run_pipeline("t_vid_audio", [audio], transcribe_mode="subtitled_video")
        self.assertEqual(result.suffix, ".zip")
        with zipfile.ZipFile(result) as zf:
            names = zf.namelist()
        self.assertTrue(any(n.endswith("/subtitles/original.srt") for n in names), names)
        self.assertTrue(any(n.endswith("/texts/original.txt") for n in names), names)

    def test_subtitled_video_batch_returns_zip_of_embedded_videos(self):
        v1 = self._make_video("batch_a.mp4")
        v2 = self._make_video("batch_b.mp4")
        result = self._run_pipeline("t_vid_batch", [v1, v2], transcribe_mode="subtitled_video")
        self.assertEqual(result.suffix, ".zip")
        with zipfile.ZipFile(result) as zf:
            mp4s = [n for n in zf.namelist() if n.endswith("/video/subtitled.mp4")]
        self.assertEqual(len(mp4s), 2, mp4s)

    def test_subtitle_and_video_zip_contains_both_subtitles_and_embedded_video(self):
        video = self._make_video("both_bundle.mp4")
        result = self._run_pipeline("t_both", [video], transcribe_mode="subtitle_and_video_zip")
        self.assertEqual(result.suffix, ".zip")
        with zipfile.ZipFile(result) as zf:
            names = zf.namelist()
            mp4_members = [n for n in names if n.endswith("/video/subtitled.mp4")]
            self.assertEqual(len(mp4_members), 1, names)
            extracted = self.root / "extracted_subtitled.mp4"
            extracted.write_bytes(zf.read(mp4_members[0]))
        self.assertTrue(any(n.endswith("/subtitles/original.srt") for n in names), names)
        self.assertTrue(any(n.endswith("/texts/original.txt") for n in names), names)
        self.assertTrue(any(n.endswith("/meta.json") for n in names), names)
        streams = self._probe_subtitle_streams(extracted)
        self.assertEqual(len(streams), 1)
        self.assertEqual(streams[0]["codec_name"], "mov_text")


if __name__ == "__main__":
    unittest.main()
