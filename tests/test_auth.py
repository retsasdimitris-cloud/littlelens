import http.cookiejar
import importlib.util
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("littlelens_server", ROOT / "local_server.py")
server_module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(server_module)


class AuthenticationApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.environment = patch.dict(os.environ, {
            "LITTLELENS_DB_PATH": str(Path(self.temp_dir.name) / "accounts.sqlite3"),
            "LITTLELENS_USERS_FILE": str(Path(self.temp_dir.name) / "users.json"),
        })
        self.environment.start()
        server_module.AUTH_ATTEMPTS.clear()
        server_module.initialize_database()
        self.server = server_module.ThreadingHTTPServer(("127.0.0.1", 0), server_module.AuthHandler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.server.server_port}"
        self.cookies = http.cookiejar.CookieJar()
        self.client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookies))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)
        self.environment.stop()
        self.temp_dir.cleanup()

    def request(self, path, payload=None, method=None, client=None):
        data = json.dumps(payload).encode() if payload is not None else None
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        try:
            response = (client or self.client).open(request)
        except urllib.error.HTTPError as error:
            response = error
        return response.status, json.loads(response.read())

    def test_signup_persists_account_and_logout_revokes_session(self):
        status, response = self.request("/api/signup", {
            "username": "Parent.One",
            "email": "parent@example.com",
            "password": "a-secure-family-passphrase",
        })
        self.assertEqual(status, 201)
        self.assertEqual(response, {"authenticated": True, "username": "Parent.One"})
        self.assertTrue(any(cookie.name == server_module.SESSION_COOKIE for cookie in self.cookies))

        with server_module.database_connection() as connection:
            user = connection.execute("SELECT username, email, password_salt, password_hash FROM users").fetchone()
        self.assertEqual(user["username"], "Parent.One")
        self.assertEqual(user["email"], "parent@example.com")
        self.assertFalse(server_module.is_placeholder_credential(user["password_salt"], user["password_hash"]))
        self.assertEqual(
            user["password_hash"],
            server_module.hash_password("a-secure-family-passphrase", user["password_salt"]),
        )
        self.assertNotIn("a-secure-family-passphrase", user["password_hash"].hex())
        self.assertFalse(Path(os.environ["LITTLELENS_USERS_FILE"]).exists())
        self.assertEqual(self.request("/api/session")[1]["username"], "Parent.One")

        status, _ = self.request("/api/logout", method="POST")
        self.assertEqual(status, 200)
        self.assertFalse(self.request("/api/session")[1]["authenticated"])

    def test_profile_data_persists_across_login_and_is_scoped_to_account(self):
        self.request("/api/signup", {
            "username": "Profile.Parent",
            "email": "profile@example.com",
            "password": "a-secure-family-passphrase",
        })
        profile = {
            "parentAccount": {"name": "Profile.Parent", "avatar": "🦉"},
            "profiles": [{
                "id": "child-1",
                "name": "Alex",
                "age": 10,
                "avatar": "🐻",
                "genres": ["Science"],
                "avoid": [],
                "learning": ["Science & discovery"],
                "likes": ["movie:Finding Nemo"],
                "searches": ["ocean"],
            }],
            "activeProfile": "child-1",
            "profileSetupComplete": True,
        }
        save_status, save_response = self.request("/api/profile", profile, method="PUT")
        self.assertEqual(save_status, 200)
        self.assertEqual(save_response, {"saved": True})

        self.request("/api/logout", method="POST")
        other_client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        login_status, _ = self.request("/api/login", {
            "username": "PROFILE.PARENT",
            "password": "a-secure-family-passphrase",
        }, client=other_client)
        self.assertEqual(login_status, 200)
        self.assertEqual(self.request("/api/profile", client=other_client), (200, {"profile": profile}))

        unauthenticated = urllib.request.build_opener()
        self.assertEqual(self.request("/api/profile", client=unauthenticated)[0], 401)

    def test_auth_screen_is_first_and_database_path_is_not_public(self):
        response = self.client.open(self.base_url + "/")
        page = response.read().decode("utf-8")
        self.assertIn('id="auth-gate"', page)
        self.assertIn('id="login-form"', page)
        self.assertIn('id="signup-form"', page)
        self.assertIn('class="app-shell" hidden', page)
        self.assertLess(page.index('id="auth-gate"'), page.index('class="app-shell" hidden'))

        private_database = ROOT / "tests" / "accounts.sqlite3"
        with patch.dict(os.environ, {"LITTLELENS_DB_PATH": str(private_database)}):
            request = urllib.request.Request(self.base_url + "/tests/accounts.sqlite3")
            try:
                self.client.open(request)
            except urllib.error.HTTPError as error:
                self.assertEqual(error.code, 404)
                error.close()
            else:
                self.fail("The account database must not be served as a static file.")

    def test_streaming_availability_route_requires_a_server_side_key(self):
        with patch.dict(os.environ, {"TMDB_API_KEY": ""}):
            status, response = self.request(
                "/api/availability?type=movie&title=Finding%20Nemo",
            )
        self.assertEqual(status, 503)
        self.assertEqual(response, {"error": "Streaming availability is not configured."})

    def test_streaming_availability_route_rejects_unsupported_media(self):
        status, response = self.request(
            "/api/availability?type=book&title=The%20Wild%20Robot",
        )
        self.assertEqual(status, 400)
        self.assertEqual(response, {"error": "A valid film or series title is required."})

    def test_login_checks_password_and_signup_rejects_duplicate_username(self):
        self.request("/api/signup", {
            "username": "Parent.One",
            "email": "parent@example.com",
            "password": "a-secure-family-passphrase",
        })
        duplicate_status, _ = self.request("/api/signup", {
            "username": "parent.one",
            "email": "parent@example.com",
            "password": "a-secure-family-passphrase",
        })
        self.assertEqual(duplicate_status, 409)

        duplicate_email_status, _ = self.request("/api/signup", {
            "username": "Another.Parent",
            "email": "PARENT@example.com",
            "password": "another-secure-passphrase",
        })
        self.assertEqual(duplicate_email_status, 409)

        self.request("/api/logout", method="POST")
        login_status, user = self.request("/api/login", {
            "username": "PARENT.ONE",
            "password": "a-secure-family-passphrase",
        })
        self.assertEqual(login_status, 200)
        self.assertEqual(user["username"], "Parent.One")

        self.request("/api/logout", method="POST")
        wrong_password_status, _ = self.request("/api/login", {
            "username": "Parent.One",
            "password": "not-the-right-password",
        })
        self.assertEqual(wrong_password_status, 401)

    def test_existing_database_account_can_sign_in_again(self):
        salt = b"existing-user-salt"
        with server_module.database_connection() as connection:
            connection.execute(
                """INSERT INTO users (username, email, password_salt, password_hash, created_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (
                    "Legacy.Parent",
                    "legacy@example.com",
                    salt,
                    server_module.hash_password("legacy-family-passphrase", salt),
                    1,
                ),
            )

        status, response = self.request("/api/login", {
            "username": "Legacy.Parent",
            "password": "legacy-family-passphrase",
        })

        self.assertEqual(status, 200)
        self.assertEqual(response["username"], "Legacy.Parent")
        self.assertFalse(Path(os.environ["LITTLELENS_USERS_FILE"]).exists())

    def test_placeholder_database_account_is_remembered_from_the_credentials_file(self):
        from credential_store import new_user_record, save_user

        save_user(new_user_record(9, "File.Parent", "file@example.com", "file-family-passphrase"))
        with server_module.database_connection() as connection:
            connection.execute(
                """INSERT INTO users (id, username, email, password_salt, password_hash, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    9,
                    "File.Parent",
                    "file@example.com",
                    server_module.placeholder_salt(),
                    server_module.placeholder_hash(),
                    1,
                ),
            )

        status, response = self.request("/api/login", {
            "username": "File.Parent",
            "password": "file-family-passphrase",
        })

        self.assertEqual(status, 200)
        self.assertEqual(response["username"], "File.Parent")
        with server_module.database_connection() as connection:
            user = connection.execute("SELECT password_salt, password_hash FROM users WHERE id = 9").fetchone()
        self.assertFalse(server_module.is_placeholder_credential(user["password_salt"], user["password_hash"]))
        self.request("/api/logout", method="POST")
        Path(os.environ["LITTLELENS_USERS_FILE"]).unlink()
        remembered_status, remembered = self.request("/api/login", {
            "username": "File.Parent",
            "password": "file-family-passphrase",
        })
        self.assertEqual(remembered_status, 200)
        self.assertEqual(remembered["username"], "File.Parent")

    def test_reviews_are_shared_between_accounts_and_scoped_to_the_author(self):
        self.request("/api/signup", {
            "username": "Parent.One",
            "email": "parent@example.com",
            "password": "a-secure-family-passphrase",
        })
        review_payload = {
            "titleKey": "movie:Finding Nemo",
            "title": "Finding Nemo",
            "score": 4,
            "fit": "Good fit",
            "comment": "We enjoyed watching this together.",
        }
        save_status, saved = self.request("/api/reviews", review_payload, method="POST")
        self.assertEqual(save_status, 200)
        self.assertEqual(saved["review"]["reviewerName"], "Parent.One")
        self.assertTrue(saved["review"]["isOwn"])

        other_client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        other_signup_status, _ = self.request("/api/signup", {
            "username": "Parent.Two",
            "email": "parent2@example.com",
            "password": "another-secure-family-passphrase",
        }, client=other_client)
        self.assertEqual(other_signup_status, 201)
        other_review_status, _ = self.request("/api/reviews", {
            **review_payload,
            "score": 3,
            "fit": "Mixed fit",
            "comment": "Some parts worked better than others.",
        }, method="POST", client=other_client)
        self.assertEqual(other_review_status, 200)

        review_path = "/api/reviews?title_key=movie%3AFinding%20Nemo"
        list_status, listed = self.request(review_path, client=other_client)
        self.assertEqual(list_status, 200)
        self.assertEqual(len(listed["reviews"]), 2)
        reviews_by_author = {review["reviewerName"]: review for review in listed["reviews"]}
        self.assertEqual(reviews_by_author["Parent.One"]["comment"], review_payload["comment"])
        self.assertFalse(reviews_by_author["Parent.One"]["isOwn"])
        self.assertTrue(reviews_by_author["Parent.Two"]["isOwn"])

        summary_status, summary = self.request("/api/review-summaries", client=other_client)
        self.assertEqual(summary_status, 200)
        self.assertEqual(summary["summaries"]["movie:Finding Nemo"], {"average": 3.5, "count": 2})

        update_status, _ = self.request("/api/reviews", {
            **review_payload,
            "score": 5,
            "fit": "Great fit",
            "comment": "Updated after a second watch.",
        }, method="POST")
        self.assertEqual(update_status, 200)
        list_status, listed = self.request(review_path, client=other_client)
        self.assertEqual(list_status, 200)
        self.assertEqual(len(listed["reviews"]), 2)
        reviews_by_author = {review["reviewerName"]: review for review in listed["reviews"]}
        self.assertEqual(reviews_by_author["Parent.One"]["score"], 5)
        self.assertEqual(reviews_by_author["Parent.Two"]["score"], 3)
        summary_status, summary = self.request("/api/review-summaries", client=other_client)
        self.assertEqual(summary_status, 200)
        self.assertEqual(summary["summaries"]["movie:Finding Nemo"], {"average": 4.0, "count": 2})

    def test_reviews_require_authentication_and_validate_input(self):
        unauthenticated = urllib.request.build_opener()
        status, _ = self.request(
            "/api/reviews?title_key=movie%3AFinding%20Nemo",
            client=unauthenticated,
        )
        self.assertEqual(status, 401)
        status, _ = self.request("/api/review-summaries", client=unauthenticated)
        self.assertEqual(status, 401)
        status, _ = self.request("/api/recommendations", client=unauthenticated)
        self.assertEqual(status, 401)
        status, _ = self.request("/api/reviews", {
            "titleKey": "movie:Finding Nemo",
            "title": "Finding Nemo",
            "score": 6,
            "fit": "Great fit",
            "comment": "Invalid score.",
        }, method="POST", client=unauthenticated)
        self.assertEqual(status, 401)

        self.request("/api/signup", {
            "username": "Review.Parent",
            "email": "review@example.com",
            "password": "a-secure-family-passphrase",
        })
        status, _ = self.request("/api/reviews", {
            "titleKey": "movie:Finding Nemo",
            "title": "Finding Nemo",
            "score": 6,
            "fit": "Great fit",
            "comment": "Invalid score.",
        }, method="POST")
        self.assertEqual(status, 400)

    def test_recommendations_use_active_child_and_saved_ratings(self):
        self.request("/api/signup", {
            "username": "Recommend.Parent",
            "email": "recommend@example.com",
            "password": "a-secure-family-passphrase",
        })
        profile = {
            "parentAccount": {"name": "Recommend.Parent", "avatar": "🦉"},
            "profiles": [
                {
                    "id": "child-1",
                    "name": "Alex",
                    "age": 5,
                    "genres": ["Action"],
                    "avoid": ["Horror & Scary Imagery"],
                    "learning": ["Critical thinking"],
                },
                {
                    "id": "child-2",
                    "name": "Sam",
                    "age": 12,
                    "genres": ["Comedy"],
                    "avoid": [],
                    "learning": [],
                },
            ],
            "activeProfile": "child-1",
            "profileSetupComplete": True,
        }
        self.assertEqual(self.request("/api/profile", profile, method="PUT")[0], 200)
        self.assertEqual(self.request("/api/reviews", {
            "titleKey": "movie:Finding Nemo",
            "title": "Finding Nemo",
            "score": 4,
            "fit": "Good fit",
            "comment": "Enjoyed this together.",
        }, method="POST")[0], 200)

        expected = [{"title": "Next title", "predicted_rating": 4.5}]
        with patch("recommender.load_catalog", return_value=[]), patch(
            "recommender.get_recommendations", return_value=expected
        ) as model, patch.object(
            server_module,
            "get_profile_recommendations",
            wraps=server_module.get_profile_recommendations,
        ) as profile_model:
            status, response = self.request(
                "/api/recommendations?profile_id=child-1"
            )

        self.assertEqual(status, 200)
        self.assertEqual(response, {"recommendations": expected})
        self.assertEqual(model.call_args.args[0], {
            "age": 5,
            "genres": ["Action"],
            "learning_and_development": ["Critical thinking"],
            "content_sensitivities": ["Horror & Scary Imagery"],
        })
        self.assertEqual(model.call_args.args[1], {"Finding Nemo": 4})
        self.assertEqual(model.call_args.kwargs["top_n"], 5)
        self.assertEqual(
            profile_model.call_args.kwargs["active_profile_id"],
            "child-1",
        )

    def test_recommendations_log_internal_errors_and_return_json_500(self):
        self.request("/api/signup", {
            "username": "Recommend.Error",
            "email": "recommend-error@example.com",
            "password": "a-secure-family-passphrase",
        })
        with patch.object(
            server_module,
            "get_profile_recommendations",
            side_effect=RuntimeError("model failure"),
        ), self.assertLogs(level="ERROR") as captured:
            status, payload = self.request("/api/recommendations")

        self.assertEqual(status, 500)
        self.assertEqual(
            payload,
            {"error": "Recommendations could not be loaded."},
        )
        self.assertIn("Traceback (most recent call last)", "\n".join(captured.output))


if __name__ == "__main__":
    unittest.main()
