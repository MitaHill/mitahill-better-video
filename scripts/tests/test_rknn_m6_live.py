"""NanoPi M6 生产环境 RKNN Whisper 端到端集成测试（仅通过公开 HTTP API 验证行为）。

运行方式（在 NanoPi M6 容器内或可访问 M6 端口的主机上）：
  BETTERVIDEO_BASE_URL=http://127.0.0.1:8501 \
  BETTERVIDEO_ADMIN_PASSWORD=<密码> \
  BETTERVIDEO_TEST_AUDIO=/tmp/jfk.wav \
  python -m unittest -v tests.test_rknn_m6_live
"""

import io
import json
import os
import re
import subprocess
import sys
import time
import unittest
import zipfile
from pathlib import Path

import requests

_SRT_TIMECODE_RE = re.compile(r"\d{2}:\d{2}:\d{2},\d{3}\s+-->\s+\d{2}:\d{2}:\d{2},\d{3}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _live_config():
    base_url = os.getenv("BETTERVIDEO_BASE_URL", "").strip().rstrip("/")
    audio_path = os.getenv("BETTERVIDEO_TEST_AUDIO", "/tmp/jfk.wav").strip()
    admin_password = os.getenv("BETTERVIDEO_ADMIN_PASSWORD", "").strip()
    return base_url, Path(audio_path), admin_password


class NanoPiM6LiveRknnWhisperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base_url, cls.audio_path, cls.admin_password = _live_config()
        if not cls.base_url:
            raise unittest.SkipTest("未设置 BETTERVIDEO_BASE_URL，跳过 NanoPi M6 实机集成测试")
        if not cls.audio_path.is_file():
            raise unittest.SkipTest(f"测试音频不存在: {cls.audio_path}")

    def _admin_session(self):
        session = requests.Session()
        if not self.admin_password:
            return session
        resp = session.post(
            f"{self.base_url}/api/admin/login",
            json={"password": self.admin_password},
            timeout=10,
        )
        self.assertEqual(resp.status_code, 200, f"管理员登录失败: {resp.text}")
        return session

    def _delete_task_if_possible(self, task_id: str):
        if not task_id or not self.admin_password:
            return
        try:
            session = self._admin_session()
            session.delete(f"{self.base_url}/api/admin/tasks/{task_id}", timeout=10)
        except Exception:
            pass

    def _wait_task_terminal(self, task_id: str, timeout_sec: float = 180.0):
        deadline = time.time() + timeout_sec
        last_payload = {}
        while time.time() < deadline:
            resp = requests.get(f"{self.base_url}/api/tasks/{task_id}", timeout=10)
            self.assertEqual(resp.status_code, 200, f"查询任务失败: {resp.text}")
            last_payload = resp.json()
            status = str(last_payload.get("status") or "").upper()
            if status in {"COMPLETED", "FAILED", "CANCELLED"}:
                return last_payload
            time.sleep(1.5)
        self.fail(f"任务 {task_id} 在 {timeout_sec}s 内未结束，最后状态: {last_payload}")

    def _extract_subtitle_texts(self, response: requests.Response):
        content_type = (response.headers.get("Content-Type") or "").lower()
        disposition = (response.headers.get("Content-Disposition") or "").lower()
        if "zip" in content_type or ".zip" in disposition or response.content[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(response.content)) as zf:
                return {name: zf.read(name).decode("utf-8", errors="replace") for name in zf.namelist()}
        return {"output.srt": response.content.decode("utf-8", errors="replace")}

    def test_slice1_default_rknn_whisper_transcribes_audio_to_srt(self):
        """切片 1：默认后端走 RKNN Whisper，提交音频产出含准确文本与合法时间码的 SRT。"""
        task_id = ""
        try:
            with self.audio_path.open("rb") as fh:
                resp = requests.post(
                    f"{self.base_url}/api/transcriptions",
                    data={
                        "whisper_model": "large-v3-turbo-q5_0",
                        "subtitle_format": "srt",
                        "language": "en",
                    },
                    files={"media_files": (self.audio_path.name, fh, "audio/wav")},
                    timeout=30,
                )
            self.assertEqual(resp.status_code, 201, f"提交转录任务失败: {resp.status_code} {resp.text}")
            task_id = resp.json()["task_id"]

            final = self._wait_task_terminal(task_id, timeout_sec=180.0)
            self.assertEqual(final.get("status"), "COMPLETED", f"任务未成功: {final}")

            result_resp = requests.get(f"{self.base_url}/api/tasks/{task_id}/result", timeout=30)
            self.assertEqual(result_resp.status_code, 200, f"下载结果失败: {result_resp.status_code}")

            files = self._extract_subtitle_texts(result_resp)
            srt_files = {k: v for k, v in files.items() if k.lower().endswith(".srt")}
            self.assertTrue(srt_files, f"结果中未找到 SRT 文件: {list(files)}")

            combined = "\n".join(srt_files.values())
            self.assertRegex(combined, _SRT_TIMECODE_RE)
            normalized_text = " ".join(combined.lower().split())
            self.assertIn("ask not what your country can do for you", normalized_text)
        finally:
            self._delete_task_if_possible(task_id)

    def test_slice2_rknn_health_and_fail_fast_probe(self):
        """切片 2：/api/health/rknn 返回 RKNN 就绪，异常设备节点立即快速失败且禁止回退 CPU。"""
        resp = requests.get(f"{self.base_url}/api/health/rknn", timeout=10)
        self.assertEqual(resp.status_code, 200, f"RKNN 健康检查失败: {resp.text}")
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertFalse(body["fallback_allowed"])
        self.assertEqual(body["checks"]["npu_device"]["driver_name"], "rknpu")
        self.assertTrue(body["checks"]["librknnrt"]["ok"])

        bad_probe = subprocess.run(
            [sys.executable, "-m", "app.src.Services.rknn_probe", "--device", "/dev/null"],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        self.assertEqual(bad_probe.returncode, 1)
        bad_payload = json.loads(bad_probe.stdout)
        self.assertFalse(bad_payload["ok"])
        self.assertFalse(bad_payload["fallback_allowed"])

    def test_slice3_rknn_whisper_with_deepseek_bilingual_translation(self):
        """切片 3：RKNN Whisper + DeepSeek 翻译产出同时间轴原文/译文/双语字幕且不泄露密钥。"""
        runtime = requests.get(f"{self.base_url}/api/transcriptions/runtime-config", timeout=10).json()
        if not (runtime.get("translation") or {}).get("enabled"):
            self.skipTest("DeepSeek 翻译未配置，跳过翻译切片")

        task_id = ""
        try:
            with self.audio_path.open("rb") as fh:
                resp = requests.post(
                    f"{self.base_url}/api/transcriptions",
                    data={
                        "whisper_model": "base-q5_1",
                        "subtitle_format": "srt",
                        "language": "en",
                        "translate_to": "zh",
                    },
                    files={"media_files": (self.audio_path.name, fh, "audio/wav")},
                    timeout=30,
                )
            self.assertEqual(resp.status_code, 201, f"提交翻译任务失败: {resp.status_code} {resp.text}")
            task_id = resp.json()["task_id"]

            final = self._wait_task_terminal(task_id, timeout_sec=180.0)
            self.assertEqual(final.get("status"), "COMPLETED", f"翻译任务未成功: {final}")
            self.assertNotIn("sk-", json.dumps(final, ensure_ascii=False))

            result_resp = requests.get(f"{self.base_url}/api/tasks/{task_id}/result", timeout=30)
            self.assertEqual(result_resp.status_code, 200)
            files = self._extract_subtitle_texts(result_resp)
            srt_files = {k: v for k, v in files.items() if k.lower().endswith(".srt")}
            self.assertGreaterEqual(len(srt_files), 3, f"应包含原文/译文/双语至少 3 份 SRT，实际: {list(srt_files)}")

            combined = "\n".join(srt_files.values())
            self.assertRegex(combined, _SRT_TIMECODE_RE)
            self.assertRegex(combined, _CJK_RE, f"译文未包含中文字符: {combined}")
        finally:
            self._delete_task_if_possible(task_id)


if __name__ == "__main__":
    unittest.main()
