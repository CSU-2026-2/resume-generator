"""Structural, security, and contract checks for services/web-ui."""
from __future__ import annotations

import unittest
from pathlib import Path

WEB_UI_ROOT = Path(__file__).resolve().parents[1]


class WebUiIntegrityTest(unittest.TestCase):
    def test_dockerfile_uses_unprivileged_nginx_and_port_8080(self):
        dockerfile = (WEB_UI_ROOT / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("nginxinc/nginx-unprivileged", dockerfile)
        self.assertIn("EXPOSE 8080", dockerfile)

    def test_nginx_conf_probes_security_headers_and_readonly_tmp(self):
        conf = (WEB_UI_ROOT / "nginx.conf").read_text(encoding="utf-8")
        self.assertIn("listen 8080;", conf)
        self.assertIn("pid /tmp/nginx.pid;", conf)
        self.assertIn("client_body_temp_path /tmp/client_temp;", conf)
        self.assertNotIn("proxy_pass", conf)
        self.assertNotIn("user nginx", conf)
        for endpoint in ("/health", "/healthz", "/ready", "/readyz"):
            self.assertIn(f"location = {endpoint}", conf)
        for header in ("X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy"):
            self.assertIn(header, conf)

    def test_static_assets_implement_contracts_and_xss_escaping(self):
        html = (WEB_UI_ROOT / "static" / "index.html").read_text(encoding="utf-8")
        css = (WEB_UI_ROOT / "static" / "styles.css").read_text(encoding="utf-8")
        js = (WEB_UI_ROOT / "static" / "app.js").read_text(encoding="utf-8")

        self.assertIn('sandbox=""', html)
        self.assertTrue(len(css) > 100)
        self.assertIn("function escapeHtml", js)

        for endpoint in (
            "/api/v1/auth/register",
            "/api/v1/auth/login",
            "/api/v1/auth/me",
            "/api/v1/auth/verify",
            "/api/v1/profile",
            "/api/v1/resumes/generate",
            "/download",
        ):
            self.assertIn(endpoint, js)


if __name__ == "__main__":
    unittest.main()
