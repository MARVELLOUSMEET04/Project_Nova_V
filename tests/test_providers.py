import json
import unittest
from unittest.mock import MagicMock, patch

from app.brain.providers import GeminiProvider, GeminiProviderError


class GeminiProviderTests(unittest.TestCase):
    @patch("app.brain.providers.urlopen")
    def test_generate_uses_secure_header_and_conversation_history(self, urlopen):
        response = MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": "Gemini answer"}]}}]}
        ).encode("utf-8")
        urlopen.return_value = response
        provider = GeminiProvider(api_key="test-key", model="gemini-test")

        answer = provider.generate(
            [
                {"role": "system", "content": "System prompt"},
                {"role": "user", "content": "First turn"},
                {"role": "assistant", "content": "Earlier answer"},
                {"role": "user", "content": "Follow-up"},
            ],
            "System prompt",
        )

        request = urlopen.call_args.args[0]
        body = json.loads(request.data.decode("utf-8"))
        self.assertEqual(answer, "Gemini answer")
        self.assertEqual(request.get_header("X-goog-api-key"), "test-key")
        self.assertNotIn("test-key", request.full_url)
        self.assertEqual(body["systemInstruction"]["parts"][0]["text"], "System prompt")
        self.assertEqual([turn["role"] for turn in body["contents"]], ["user", "model", "user"])

    def test_missing_key_fails_without_network_access(self):
        provider = GeminiProvider(api_key="")
        with patch("app.brain.providers.urlopen") as urlopen:
            with self.assertRaisesRegex(GeminiProviderError, "GEMINI_API_KEY"):
                provider.generate([], "system")
        urlopen.assert_not_called()

    @patch("app.brain.providers.urlopen")
    def test_transient_503_falls_back_to_next_gemini_model(self, urlopen):
        from io import BytesIO
        from urllib.error import HTTPError

        err_503 = HTTPError(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent",
            503,
            "Service Unavailable",
            hdrs=None,
            fp=BytesIO(b'{"error":{"message":"High demand"}}'),
        )
        ok_resp = MagicMock()
        ok_resp.__enter__.return_value.read.return_value = json.dumps(
            {"candidates": [{"content": {"parts": [{"text": "Fallback OK"}]}}]}
        ).encode("utf-8")
        urlopen.side_effect = [err_503, ok_resp]

        provider = GeminiProvider(api_key="test-key", model="gemini-3.8-flash")
        reply = provider.analyze_image(b"\x89PNG\r\n", "image/png", "What is on screen?", "System")
        self.assertEqual(reply, "Fallback OK")
        self.assertEqual(urlopen.call_count, 2)
        self.assertIn("gemini-3.5-flash", urlopen.call_args_list[1].args[0].full_url)


if __name__ == "__main__":
    unittest.main()
