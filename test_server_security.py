import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from server import create_app
from web_test_support import launch_token


class ServerSecurityTests(unittest.TestCase):
    def test_untrusted_host_origin_and_cross_site_requests_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            client = create_app(Path(directory) / "tasks.sqlite3").test_client()
            self.assertEqual(client.get("/", headers={"Host": "untrusted.invalid"}).status_code, 400)
            page = client.get("/", base_url="http://127.0.0.1:5500")
            self.assertEqual(page.headers["Cache-Control"], "no-store")
            token = launch_token(page.get_data(as_text=True))
            headers = {"Host": "127.0.0.1:5500", "X-Voices-Token": token}
            with patch("server.register_project", return_value=("fixture", "fixture", True)) as register:
                for origin in ("null", "http://untrusted.invalid", "http://127.0.0.1:5501", ""):
                    reply = client.post("/api/projects", json={}, headers={**headers, "Origin": origin})
                    self.assertEqual(reply.status_code, 403)
                response = client.post("/api/projects", json={},
                                       headers={**headers, "Sec-Fetch-Site": "same-site"})
                self.assertEqual(response.status_code, 403)
                self.assertEqual(client.post("/api/projects", json={}).status_code, 403)
                self.assertEqual(client.post("/upload_image").status_code, 403)
                self.assertEqual(client.get("/api/tasks", headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
                register.assert_not_called()
                response = client.post("/api/projects", json={"path": "fixture"},
                                       headers={**headers, "Origin": "http://127.0.0.1:5500"})
                self.assertEqual(response.status_code, 201)

    def test_token_expires_on_launch_and_index_alias_supplies_current_token(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            first = create_app(database).test_client()
            token = launch_token(first.get("/").get_data(as_text=True))
            second = create_app(database).test_client()
            current = launch_token(second.get("/index.html").get_data(as_text=True))
            self.assertNotEqual(current, token)
            reply = second.post("/api/projects", json={}, headers={"X-Voices-Token": token})
            self.assertEqual(reply.status_code, 403)
