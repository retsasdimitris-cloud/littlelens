import io
import json
import importlib
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import MagicMock, patch

import app as vercel_app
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

    def test_vercel_app_reports_missing_account_storage(self):
        environ = {
            "REQUEST_METHOD": "GET",
            "PATH_INFO": "/api/session",
            "QUERY_STRING": "",
            "wsgi.input": io.BytesIO(),
        }
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("POSTGRES_URL", None)
            os.environ.pop("DATABASE_URL", None)
            status, payload = self.wsgi(environ)
            recommendation_status, recommendation_payload = self.wsgi({
                **environ,
                "PATH_INFO": "/api/recommendations",
                "QUERY_STRING": "profile_id=child-1",
            })
        self.assertEqual(status, "503 Service Unavailable")
        self.assertIn("POSTGRES_URL", payload["error"])
        self.assertEqual(recommendation_status, "503 Service Unavailable")
        self.assertIn("POSTGRES_URL", recommendation_payload["error"])

    def test_vercel_app_serves_the_sign_in_page(self):
        status, body, headers = self.wsgi_raw({
            "REQUEST_METHOD": "GET",
            "PATH_INFO": "/",
            "QUERY_STRING": "",
            "wsgi.input": io.BytesIO(),
        })
        self.assertEqual(status, "200 OK")
        self.assertIn("text/html", headers["Content-Type"])
        self.assertIn(b'id="auth-gate"', body)

    def wsgi(self, environ):
        status, body, _ = self.wsgi_raw(environ)
        return status, json.loads(body)

    def wsgi_raw(self, environ):
        captured = {}

        def start_response(status, headers):
            captured["status"] = status
            captured["headers"] = dict(headers)

        body = b"".join(vercel_app.app(environ, start_response))
        return captured["status"], body, captured["headers"]

    def test_api_modules_export_vercel_handler_classes(self):
        for route in ("session", "signup", "login", "logout", "profile", "reviews", "review-summaries", "recommendations", "availability"):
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

    @patch("auth_backend.client_session", return_value={"id": 7, "username": "Profile.Parent"})
    @patch("auth_backend.ensure_schema")
    @patch("auth_backend.connect_database")
    def test_profile_route_returns_persisted_account_data(self, connect_database, ensure_schema, client_session):
        connection = MagicMock()
        cursor = MagicMock()
        connect_database.return_value.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        profile = {
            "parentAccount": {"name": "Profile.Parent", "avatar": "🦉"},
            "profiles": [{"id": "child-1", "name": "Alex"}],
            "activeProfile": "child-1",
            "profileSetupComplete": True,
        }
        cursor.fetchone.return_value = {"data": profile}

        status, payload, _ = self.request("profile", "/api/profile")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"profile": profile})
        ensure_schema.assert_called_once()
        client_session.assert_called_once()
        cursor.execute.assert_called_once_with(
            "SELECT data FROM user_profiles WHERE user_id = %s",
            (7,),
        )

    @patch("auth_backend.client_session", return_value={"id": 7, "username": "Profile.Parent"})
    @patch("auth_backend.ensure_schema")
    @patch("auth_backend.connect_database")
    def test_profile_route_saves_valid_account_data(self, connect_database, ensure_schema, client_session):
        connection = MagicMock()
        cursor = MagicMock()
        connect_database.return_value.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        profile = {
            "parentAccount": {"name": "Profile.Parent", "avatar": "🦉"},
            "profiles": [{"id": "child-1", "name": "Alex"}],
            "activeProfile": "child-1",
            "profileSetupComplete": True,
        }

        status, payload, _ = self.request(
            "profile",
            "/api/profile",
            method="PUT",
            headers={"Content-Type": "application/json"},
            body=json.dumps(profile).encode(),
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"saved": True})
        ensure_schema.assert_called_once()
        client_session.assert_called_once()
        self.assertIn("INSERT INTO user_profiles", cursor.execute.call_args.args[0])

    @patch("auth_backend.client_session", return_value={"id": 7, "username": "Profile.Parent"})
    @patch("auth_backend.ensure_schema")
    @patch("auth_backend.connect_database", side_effect=RuntimeError("database unavailable"))
    def test_profile_route_returns_json_when_database_is_unavailable(self, connect_database, ensure_schema, client_session):
        status, payload, headers = self.request("profile", "/api/profile")
        self.assertEqual(status, 500)
        self.assertEqual(payload, {"error": "The account service is temporarily unavailable."})
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")
        ensure_schema.assert_called_once()
        client_session.assert_called_once()

    def test_unsupported_api_methods_return_json(self):
        status, payload, headers = self.request("profile", "/api/profile", method="DELETE")
        self.assertEqual(status, 501)
        self.assertEqual(payload, {"error": "Method not allowed."})
        self.assertEqual(headers["Content-Type"], "application/json; charset=utf-8")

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

    def test_signup_and_login_persist_hashed_passwords_in_the_database(self):
        connection = MagicMock()
        cursor = MagicMock()
        connection.__enter__.return_value = connection
        connection.cursor.return_value.__enter__.return_value = cursor
        stored_user = {}

        def execute(sql, params=None):
            if "INSERT INTO users" in sql:
                stored_user.update({
                    "id": 41,
                    "username": params[0],
                    "email": params[1],
                    "password_salt": params[2],
                    "password_hash": params[3],
                })

        cursor.execute.side_effect = execute
        cursor.fetchone.side_effect = lambda: dict(stored_user)
        signup_payload = {
            "username": "File.Parent",
            "email": "file@example.com",
            "password": "a-secure-family-passphrase",
        }
        headers = {"Content-Type": "application/json"}
        with (
            patch("auth_backend.ensure_schema"),
            patch("auth_backend.auth_rate_limited", return_value=False),
            patch("auth_backend.connect_database", return_value=connection),
        ):
            signup_status, signup_response, _ = self.request(
                "signup",
                "/api/signup",
                method="POST",
                headers=headers,
                body=json.dumps(signup_payload).encode(),
            )
            login_status, login_response, _ = self.request(
                "login",
                "/api/login",
                method="POST",
                headers=headers,
                body=json.dumps({
                    "username": "FILE.PARENT",
                    "password": signup_payload["password"],
                }).encode(),
            )

        self.assertEqual(signup_status, 201)
        self.assertEqual(signup_response, {"authenticated": True, "username": "File.Parent"})
        self.assertEqual(login_status, 200)
        self.assertEqual(login_response, {"authenticated": True, "username": "File.Parent"})
        self.assertNotEqual(stored_user["password_hash"], signup_payload["password"].encode())
        self.assertFalse(auth_backend.is_placeholder_credential(
            stored_user["password_salt"],
            stored_user["password_hash"],
        ))
        self.assertEqual(
            stored_user["password_hash"],
            auth_backend.hash_password(signup_payload["password"], stored_user["password_salt"]),
        )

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

    def test_recommendations_route_loads_account_profile_and_ratings(self):
        profile = {
            "profiles": [{"id": "child-1", "age": 8, "genres": ["Action"]}],
            "activeProfile": "child-1",
            "profileSetupComplete": True,
        }
        connection = MagicMock()
        cursor = MagicMock()
        cursor.fetchone.return_value = {"data": profile}
        cursor.fetchall.return_value = [{"title": "Finding Nemo", "score": 4}]
        connection.cursor.return_value.__enter__.return_value = cursor
        recommendation_items = [{"title": "Toy Story"}]

        with (
            patch("auth_backend.ensure_schema") as ensure_schema,
            patch("auth_backend.client_session", return_value={"id": 7}) as client_session,
            patch("auth_backend.connect_database") as connect_database,
            patch(
                "auth_backend.recommender.get_profile_recommendations",
                return_value=recommendation_items,
            ) as model,
        ):
            connect_database.return_value.__enter__.return_value = connection
            status, payload, _ = self.request(
                "recommendations", "/api/recommendations?profile_id=child-1"
            )

        self.assertEqual(status, 200)
        self.assertEqual(payload, {"recommendations": recommendation_items})
        model.assert_called_once_with(
            profile,
            {"Finding Nemo": 4},
            top_n=5,
            active_profile_id="child-1",
        )
        self.assertEqual(cursor.execute.call_count, 2)
        ensure_schema.assert_called_once()
        client_session.assert_called_once()
        self.assertEqual(vercel_app.ACCOUNT_ROUTES["recommendations"], {"GET"})

    def test_recommendations_route_logs_internal_errors_and_returns_json_500(self):
        connection = MagicMock()
        cursor = MagicMock()
        cursor.fetchone.return_value = {"data": None}
        cursor.fetchall.return_value = []
        connection.cursor.return_value.__enter__.return_value = cursor

        with (
            patch("auth_backend.ensure_schema"),
            patch("auth_backend.client_session", return_value={"id": 7}),
            patch("auth_backend.connect_database") as connect_database,
            patch(
                "auth_backend.recommender.get_profile_recommendations",
                side_effect=RuntimeError("model failure"),
            ),
        ):
            connect_database.return_value.__enter__.return_value = connection
            status, payload, _ = self.request(
                "recommendations", "/api/recommendations"
            )

        self.assertEqual(status, 500)
        self.assertEqual(
            payload,
            {"error": "Recommendations could not be loaded."},
        )


if __name__ == "__main__":
    unittest.main()
