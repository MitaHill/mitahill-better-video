import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from app.src.Api.app_factory import create_app
from app.src.Api.services.admin import transcription_config
from app.src.Api.services.admin.transcription_catalog import list_transcription_models
from app.src.Config import settings as config
from app.src.Database import core as db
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
        temp_dir = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.object(db, "DB_PATH", Path(temp_dir) / "tasks.db"))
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

    def test_only_subtitle_requests_reach_the_transcription_queue(self):
        for fields, error in (
            ({"transcription_backend": "whisper", "whisper_model": "large-v3-turbo-q5_0"}, "Whisper 模型尚未安装"),
            ({"transcription_backend": "elevenlabs"}, "ELEVENLABS_API_KEY"),
            ({"transcribe_mode": "subtitled_video"}, "只支持字幕导出"),
        ):
            with self.subTest(fields=fields):
                response = self.client.post("/api/transcriptions", data=fields)
                self.assertEqual(response.status_code, 400)
                self.assertIn(error, response.json["error"])

        for method, endpoint in (
            ("POST", "/api/chains"),
            ("POST", "/api/admin/debug/test-transcription-model"),
        ):
            with self.subTest(endpoint=endpoint):
                self.assertIn(self.client.open(endpoint, method=method).status_code, (404, 405))

        # 视频超分接口与免密管理页已对 NanoPi M6 开放
        self.assertEqual(self.client.post("/api/tasks").status_code, 400)
        self.assertEqual(self.client.post("/api/tasks/batch").status_code, 400)
        self.assertEqual(self.client.get("/api/admin/overview").status_code, 200)
        self.assertEqual(self.client.get("/api/admin/session").json["auth_required"], False)

    def test_queued_translation_uses_server_side_key_only_for_the_configured_address(self):
        base_url = "https://translation.example.com"
        with patch.multiple(
            config,
            TRANSCRIPTION_TRANSLATOR_PROVIDER="openai_compatible",
            TRANSCRIPTION_TRANSLATOR_BASE_URL=base_url,
            TRANSCRIPTION_TRANSLATOR_MODEL="deepseek-flash",
            TRANSCRIPTION_TRANSLATOR_API_KEY="fixture-key",
        ):
            self.check_translation_credentials(base_url)

    def check_translation_credentials(self, base_url):
        transcription_config.update_transcription_config({
            "translation": {"base_url": "https://ignored.example.com", "api_key": "ignored"}
        })
        self.assertEqual(transcription_config.get_transcription_config()["translation"]["api_key"], "")
        public = transcription_config.get_public_transcription_config()
        self.assertTrue(public["translation"]["api_key_configured"])
        self.assertNotIn("api_key", public["translation"])

        from app.src.Api.task_parsers.transcription import parse_transcription_task_params

        task_params = parse_transcription_task_params({"translate_to": "zh"})
        self.assertNotIn("translator_api_key", task_params)
        self.assertEqual(task_params["transcription_backend"], "whisper")
        self.assertEqual(task_params["whisper_model"], "large-v3-turbo-q5_0")
        self.assertEqual(normalize_transcription_options(task_params)["translator_api_key"], "fixture-key")

        self.assertEqual(task_params["translator_base_url"], base_url)
        with patch.object(config, "TRANSCRIPTION_TRANSLATOR_BASE_URL", "https://other.example.com"):
            with self.assertRaisesRegex(ValueError, "翻译服务地址已变更"):
                normalize_transcription_options(task_params)


if __name__ == "__main__":
    unittest.main()
