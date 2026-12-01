import unittest
import json
from pathlib import Path

from app.api.server import NovaApiServer


class NovaApiServerTests(unittest.TestCase):
    def test_bearer_token_is_required_and_compared_exactly(self):
        self.assertTrue(NovaApiServer.is_authorized("Bearer secret-token", "secret-token"))
        self.assertFalse(NovaApiServer.is_authorized("secret-token", "secret-token"))
        self.assertFalse(NovaApiServer.is_authorized("Bearer wrong", "secret-token"))

    def test_loopback_hosts_are_distinguished_from_network_hosts(self):
        self.assertTrue(NovaApiServer._is_loopback("127.0.0.1"))
        self.assertTrue(NovaApiServer._is_loopback("localhost"))
        self.assertFalse(NovaApiServer._is_loopback("0.0.0.0"))
        self.assertFalse(NovaApiServer._is_loopback("192.168.1.20"))

    def test_token_is_required_before_server_creation(self):
        with self.assertRaisesRegex(ValueError, "NOVA_REMOTE_TOKEN"):
            NovaApiServer(brain=object(), host="127.0.0.1", token="short")

    def test_non_loopback_http_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "requires TLS"):
            NovaApiServer(
                brain=object(),
                host="0.0.0.0",
                token="x" * 40,
                tls_certfile="",
                tls_keyfile="",
            )

    def test_browser_companion_uses_session_storage_and_safe_text_rendering(self):
        web_directory = Path(__file__).resolve().parents[1] / "app" / "api" / "web"
        html = (web_directory / "index.html").read_text(encoding="utf-8")
        script = (web_directory / "app.js").read_text(encoding="utf-8")
        self.assertIn('src="/app.js"', html)
        self.assertIn('href="/styles.css"', html)
        self.assertIn('rel="manifest"', html)
        self.assertIn("sessionStorage", script)
        self.assertIn("textContent", script)
        self.assertNotIn("innerHTML", script)

    def test_companion_has_installable_manifest_and_never_caches_api(self):
        web_directory = Path(__file__).resolve().parents[1] / "app" / "api" / "web"
        manifest = json.loads((web_directory / "manifest.webmanifest").read_text(encoding="utf-8"))
        worker = (web_directory / "service-worker.js").read_text(encoding="utf-8")
        server = (web_directory.parent / "server.py").read_text(encoding="utf-8")
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["id"], "/")
        self.assertEqual(
            {icon["sizes"] for icon in manifest["icons"] if icon["type"] == "image/png"},
            {"192x192", "512x512"},
        )
        self.assertTrue((web_directory / "icon-192.png").is_file())
        self.assertTrue((web_directory / "icon-512.png").is_file())
        self.assertIn('"/service-worker.js"', server)
        self.assertIn('url.pathname.startsWith("/v1/") || url.search', worker)
        self.assertIn("STATIC_ASSETS.includes(url.pathname)", worker)


if __name__ == "__main__":
    unittest.main()
