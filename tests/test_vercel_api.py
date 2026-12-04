import json
import importlib
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, patch

import auth_backend


class VercelApiTests(unittest.TestCase):
    def request(self, route, path, method="GET", headers=None, body=None):
        handler = auth_backend.create_handler(route)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            request = urllib.request.Request(
                f"http://127.0.0.1:{server.server_port}{path}",
                data=body,
                method=method,
                headers=headers or {},
            )
            try:
                response = urllib.request.urlopen(request)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                return response.status, json.loads(response.read()), response.headers
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_api_modules_export_vercel_handler_classes(self):
        for route in ("session", "signup", "login", "logout", "reviews", "review-summaries", "availability"):
            with self.subTest(route=route):
                module = importlib.import_module(f"api.{route}")
                self.assertTrue(issubclass(module.handler, BaseHTTPRequestHandler))

    @patch("auth_backend.client_session", return_value=None)
    @patch("auth_backend.ensure_schema")
    def test_session_route_returns_unauthenticated_json(self, ensure_schema, client_session):
        status, payload, headers = self.request("session", "/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"authenticated": False, "username": None})
        self.assertEqual(headers["Cache-Control"], "no-store")
        ensure_schema.assert_called_once()
        client_session.assert_called_once()

    @patch("auth_backend.ensure_schema")
    def test_auth_route_rejects_cross_origin_post(self, ensure_schema):
        status, payload, _ = self.request(
            "login",
            "/api/login",
            method="POST",
            headers={"Origin": "https://attacker.example", "Host": "localhost"},
            body=b"{}",
        )
        self.assertEqual(status, 403)
        self.assertEqual(payload, {"error": "Request origin was rejected."})
        ensure_schema.assert_not_called()

    @patch("auth_backend.client_session", return_value=None)
    @patch("auth_backend.ensure_schema")
    def test_reviews_route_requires_a_session(self, ensure_schema, client_session):
        status, payload, _ = self.request(
            "reviews",
            "/api/reviews?title_key=movie%3AFinding%20Nemo",
        )
        self.assertEqual(status, 401)
        self.assertEqual(payload, {"error": "Please sign in to view reviews."})
        ensure_schema.assert_called_once()
        client_session.assert_called_once()

    @patch("auth_backend.client_session", return_value=None)
    @patch("auth_backend.ensure_schema")
    def test_review_summaries_route_requires_a_session(self, ensure_schema, client_session):
        status, payload, _ = self.request("review-summaries", "/api/review-summaries")
        self.assertEqual(status, 401)
        self.assertEqual(payload, {"error": "Please sign in to view review ratings."})
        ensure_schema.assert_called_once()
        client_session.assert_called_once()

    @patch("auth_backend.client_session", return_value={"username": "Review.Parent"})
    @patch("auth_backend.ensure_schema")
    @patch("auth_backend.connect_database")
    def test_review_summaries_route_returns_aggregates(self, connect_database, ensure_schema, client_session):
        connection = MagicMock()
        cursor = MagicMock()
        connect_database.return_value.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        cursor.fetchall.return_value = [{
            "title_key": "movie:Finding Nemo",
            "average_score": 4.5,
            "review_count": 2,
        }]

        status, payload, _ = self.request("review-summaries", "/api/review-summaries")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"summaries": {"movie:Finding Nemo": {"average": 4.5, "count": 2}}})
        ensure_schema.assert_called_once()
        client_session.assert_called_once()
        cursor.execute.assert_called_once()


if __name__ == "__main__":
    unittest.main()
