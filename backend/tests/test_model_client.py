import io
import json
import sys
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.pipeline import media_catalog, model_client


class ModelClientTests(unittest.TestCase):
    provider = {"base_url": "https://example.test/v1", "model": "test-model",
                "api_key": "test-secret", "temperature": 1}

    def test_bgm_request_uses_configured_model_and_temperature(self):
        guidance = {field: "test" for field in ("style", "tempo", "instruments", "mood", "reason")}
        response = {"choices": [{"message": {"content": json.dumps(guidance)}}]}
        project = SimpleNamespace(storyboard={}, request={}, planning={}, copywriting_text="")
        with patch.object(model_client.urllib.request, "urlopen",
                          return_value=io.BytesIO(json.dumps(response).encode())) as request:
            result = media_catalog.recommend_bgm(project, self.provider)
        body = json.loads(request.call_args.args[0].data)
        self.assertEqual(body["temperature"], 1)
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(result["style"], "test")

    def test_http_error_is_safe_and_legacy_calls_still_return_none(self):
        error = urllib.error.HTTPError("https://example.test", 400, "test-secret", {}, None)
        with patch.object(model_client.urllib.request, "urlopen", side_effect=error):
            self.assertIsNone(model_client.call_model(self.provider, []))
            with self.assertRaisesRegex(model_client.ModelCallError, "HTTP 400") as raised:
                model_client.call_model(self.provider, [], raise_on_error=True)
        self.assertNotIn("test-secret", str(raised.exception))

    def test_connection_failure_retries_and_reports_call_failure(self):
        with patch.object(model_client.urllib.request, "urlopen",
                          side_effect=urllib.error.URLError("TLS failed")) as request, \
                patch.object(model_client.time, "sleep"), \
                self.assertRaisesRegex(model_client.ModelCallError, "连接失败"):
            model_client.call_model(self.provider, [], raise_on_error=True)
        self.assertEqual(request.call_count, 4)

    def test_empty_content_reports_missing_reply(self):
        with patch.object(model_client.urllib.request, "urlopen",
                          side_effect=lambda *a, **kw: io.BytesIO(
                              b'{"choices":[{"message":{"content":null}}]}')), \
                patch.object(model_client.time, "sleep"), \
                self.assertRaisesRegex(model_client.ModelCallError, "未返回有效回复"):
            model_client.call_model(self.provider, [], raise_on_error=True)
