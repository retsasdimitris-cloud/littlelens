#!/usr/bin/env python3
import hashlib
import hmac
import http.cookies
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from credential_store import (
    credentials_path,
    find_user as find_stored_user,
    hash_password,
    is_placeholder_credential,
    new_password_material,
    placeholder_hash,
    placeholder_salt,
)
from recommender import RecommendationProfileError, get_profile_recommendations
from streaming_availability import (
    AvailabilityConfigurationError,
    AvailabilityLookupError,
    get_watch_providers,
)


ROOT = Path(__file__).resolve().parent
SESSION_COOKIE = "littlelens_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 7
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,31}$")
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
AUTH_ATTEMPTS = {}
REVIEW_FITS = {"Not a fit", "Poor fit", "Mixed fit", "Good fit", "Great fit"}
TITLE_TYPES = {"movie", "series", "game", "book", "creator"}
DB_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    email TEXT NOT NULL COLLATE NOCASE UNIQUE,
    password_salt BLOB NOT NULL,
    password_hash BLOB NOT NULL,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
CREATE TABLE IF NOT EXISTS reviews (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    title_key TEXT NOT NULL,
    title TEXT NOT NULL,
    score INTEGER NOT NULL CHECK(score BETWEEN 1 AND 5),
    fit TEXT NOT NULL CHECK(fit IN ('Not a fit', 'Poor fit', 'Mixed fit', 'Good fit', 'Great fit')),
    comment TEXT NOT NULL CHECK(length(comment) BETWEEN 1 AND 600),
    created_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, title_key)
);
CREATE INDEX IF NOT EXISTS reviews_by_title ON reviews(title_key, created_at);
CREATE TABLE IF NOT EXISTS user_profiles (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    data TEXT NOT NULL CHECK(json_valid(data)),
    updated_at INTEGER NOT NULL
);
"""


def database_path():
    configured_path = os.environ.get("LITTLELENS_DB_PATH")
    if configured_path:
        return Path(configured_path).expanduser().resolve()
    project_path = ROOT / "data" / "littlelens.sqlite3"
    legacy_path = Path.home() / ".local" / "share" / "littlelens" / "littlelens.sqlite3"
    if not project_path.exists() and legacy_path.exists():
        return legacy_path.resolve()
    return project_path.resolve()


def is_private_static_path(url_path):
    relative = unquote(urlsplit(url_path).path).lstrip("/")
    if not relative:
        return False
    candidate = (ROOT / relative).resolve()
    try:
        candidate.relative_to(ROOT)
    except ValueError:
        return False
    private_names = {"users.json", "users.json.lock", "littlelens.sqlite3", "littlelens.sqlite3-shm", "littlelens.sqlite3-wal"}
    if candidate.name in private_names or candidate.suffix in {".sqlite3", ".sqlite", ".db"}:
        return True
    if candidate.name.endswith((".sqlite3-shm", ".sqlite3-wal")):
        return True
    private_roots = [(ROOT / "data").resolve()]
    try:
        private_roots.append(database_path().parent)
    except OSError:
        pass
    for private_root in private_roots:
        try:
            candidate.relative_to(private_root)
        except ValueError:
            continue
        return True
    return False


def connect_database():
    path = database_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


@contextmanager
def database_connection():
    connection = connect_database()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_database():
    with database_connection() as connection:
        connection.executescript(DB_SCHEMA)
    database_path().chmod(0o600)


class AuthHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def send_error(self, code, message=None, explain=None):
        if urlsplit(self.path).path.startswith("/api/"):
            error = "Method not allowed." if code == 501 else "Invalid request."
            self.send_json(code, {"error": error})
            return
        super().send_error(code, message, explain)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        super().end_headers()

    def translate_path(self, path):
        requested_path = Path(super().translate_path(path)).resolve()
        db_path = database_path()
        protected_paths = {
            db_path,
            db_path.with_name(db_path.name + "-journal"),
            db_path.with_name(db_path.name + "-shm"),
            db_path.with_name(db_path.name + "-wal"),
        }
        credentials_file = credentials_path()
        protected_paths.update({
            credentials_file,
            credentials_file.with_suffix(credentials_file.suffix + ".lock"),
            (ROOT / "data").resolve(),
        })
        if requested_path in protected_paths or (requested_path == db_path.parent and requested_path != ROOT):
            return str(ROOT / "__private_database__")
        try:
            requested_path.relative_to((ROOT / "data").resolve())
        except ValueError:
            pass
        else:
            return str(ROOT / "__private_database__")
        if requested_path.parent == credentials_file.parent and requested_path.name.startswith(f".{credentials_file.name}."):
            return str(ROOT / "__private_credentials__")
        return str(requested_path)

    def send_json(self, status, payload, extra_headers=()):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        cache_control = next(
            (value for name, value in extra_headers if name.lower() == "cache-control"),
            "no-store",
        )
        self.send_header("Cache-Control", cache_control)
        for name, value in extra_headers:
            if name.lower() == "cache-control":
                continue
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("Send account details as JSON.")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise ValueError("Invalid request body.") from error
        if length < 1 or length > 65536:
            raise ValueError("Invalid request body.")
        try:
            payload = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise ValueError("Invalid request body.") from error
        if not isinstance(payload, dict):
            raise ValueError("Invalid request body.")
        return payload

    def request_is_same_origin(self):
        origin = self.headers.get("Origin")
        if not origin:
            return True
        parsed_origin = urlsplit(origin)
        return parsed_origin.scheme in {"http", "https"} and parsed_origin.netloc == self.headers.get("Host")

    def client_session(self):
        cookie = http.cookies.SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except http.cookies.CookieError:
            return None
        morsel = cookie.get(SESSION_COOKIE)
        if morsel is None:
            return None
        token_hash = hashlib.sha256(morsel.value.encode("ascii", errors="ignore")).hexdigest()
        with database_connection() as connection:
            return connection.execute(
                """SELECT users.id, users.username
                   FROM sessions JOIN users ON users.id = sessions.user_id
                   WHERE sessions.token_hash = ? AND sessions.expires_at > ?""",
                (token_hash, int(time.time())),
            ).fetchone()

    def make_session(self, user_id):
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        expires_at = int(time.time()) + SESSION_MAX_AGE
        with database_connection() as connection:
            connection.execute("DELETE FROM sessions WHERE expires_at <= ?", (int(time.time()),))
            connection.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                (token_hash, user_id, expires_at),
            )
        cookie = f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_MAX_AGE}"
        if os.environ.get("LITTLELENS_COOKIE_SECURE") == "1":
            cookie += "; Secure"
        return cookie

    def auth_rate_limited(self):
        now = time.monotonic()
        address = self.client_address[0]
        recent = [attempt for attempt in AUTH_ATTEMPTS.get(address, []) if now - attempt < 600]
        AUTH_ATTEMPTS[address] = recent
        if len(recent) >= 10:
            return True
        recent.append(now)
        return False

    def do_GET(self):
        path = urlsplit(self.path).path
        if is_private_static_path(self.path):
            self.send_error(404)
            return
        if path == "/api/session":
            user = self.client_session()
            self.send_json(200, {"authenticated": bool(user), "username": user["username"] if user else None})
            return
        if path == "/api/availability":
            query = parse_qs(urlsplit(self.path).query)
            media_type = query.get("type", [""])[0]
            title = query.get("title", [""])[0].strip()
            if media_type not in {"movie", "series"} or not title or len(title) > 250:
                self.send_json(400, {"error": "A valid film or series title is required."})
                return
            try:
                availability = get_watch_providers(title, media_type)
            except AvailabilityConfigurationError as error:
                self.send_json(503, {"error": str(error)})
                return
            except AvailabilityLookupError as error:
                self.send_json(502, {"error": str(error)})
                return
            self.send_json(
                200,
                availability,
                [("Cache-Control", "public, max-age=3600, stale-while-revalidate=86400")],
            )
            return
        if path == "/api/review-summaries":
            user = self.client_session()
            if not user:
                self.send_json(401, {"error": "Please sign in to view review ratings."})
                return
            with database_connection() as connection:
                rows = connection.execute(
                    """SELECT title_key, AVG(score) AS average_score, COUNT(*) AS review_count
                       FROM reviews
                       GROUP BY title_key"""
                ).fetchall()
            summaries = {
                row["title_key"]: {
                    "average": float(row["average_score"]),
                    "count": row["review_count"],
                }
                for row in rows
            }
            self.send_json(200, {"summaries": summaries})
            return
        if path == "/api/profile":
            user = self.client_session()
            if not user:
                self.send_json(401, {"error": "Please sign in to view your profile."})
                return
            with database_connection() as connection:
                row = connection.execute(
                    "SELECT data FROM user_profiles WHERE user_id = ?",
                    (user["id"],),
                ).fetchone()
            self.send_json(200, {"profile": json.loads(row["data"]) if row else None})
            return
        if path == "/api/recommendations":
            user = self.client_session()
            if not user:
                self.send_json(401, {"error": "Please sign in to view recommendations."})
                return
            try:
                active_profile_id = parse_qs(urlsplit(self.path).query).get(
                    "profile_id", [None]
                )[0]
                with database_connection() as connection:
                    profile_row = connection.execute(
                        "SELECT data FROM user_profiles WHERE user_id = ?",
                        (user["id"],),
                    ).fetchone()
                    rating_rows = connection.execute(
                        "SELECT title, score FROM reviews WHERE user_id = ?",
                        (user["id"],),
                    ).fetchall()
                profile_data = json.loads(profile_row["data"]) if profile_row else None
                ratings = {row["title"]: row["score"] for row in rating_rows}
                recommendations = get_profile_recommendations(
                    profile_data,
                    ratings,
                    top_n=5,
                    active_profile_id=active_profile_id,
                )
            except RecommendationProfileError as error:
                self.send_json(409, {"error": str(error)})
                return
            except Exception:
                logging.exception("Recommendations endpoint failed")
                self.send_json(500, {"error": "Recommendations could not be loaded."})
                return
            self.send_json(200, {"recommendations": recommendations})
            return
        if path == "/api/reviews":
            user = self.client_session()
            if not user:
                self.send_json(401, {"error": "Please sign in to view reviews."})
                return
            title_key = parse_qs(urlsplit(self.path).query).get("title_key", [""])[0]
            title_type, separator, title = title_key.partition(":")
            if not separator or title_type not in TITLE_TYPES or not title or len(title) > 250:
                self.send_json(400, {"error": "A valid title is required."})
                return
            with database_connection() as connection:
                rows = connection.execute(
                    """SELECT reviews.title, reviews.score, reviews.fit, reviews.comment,
                              reviews.created_at, users.username
                       FROM reviews JOIN users ON users.id = reviews.user_id
                       WHERE reviews.title_key = ?
                       ORDER BY reviews.created_at DESC, users.username COLLATE NOCASE""",
                    (title_key,),
                ).fetchall()
            reviews = [{
                "title": row["title"],
                "reviewerName": row["username"],
                "score": row["score"],
                "fit": row["fit"],
                "comment": row["comment"],
                "createdAt": row["created_at"],
                "isOwn": row["username"].casefold() == user["username"].casefold(),
            } for row in rows]
            self.send_json(200, {"reviews": reviews})
            return
        if path.startswith("/api/"):
            self.send_json(404, {"error": "Not found."})
            return
        super().do_GET()

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in {"/api/signup", "/api/login", "/api/logout", "/api/reviews"}:
            self.send_json(404, {"error": "Not found."})
            return
        if not self.request_is_same_origin():
            self.send_json(403, {"error": "Request origin was rejected."})
            return
        if path == "/api/logout":
            cookie = http.cookies.SimpleCookie()
            try:
                cookie.load(self.headers.get("Cookie", ""))
            except http.cookies.CookieError:
                pass
            morsel = cookie.get(SESSION_COOKIE)
            if morsel:
                token_hash = hashlib.sha256(morsel.value.encode("ascii", errors="ignore")).hexdigest()
                with database_connection() as connection:
                    connection.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
            self.send_json(
                200,
                {"authenticated": False},
                [(
                    "Set-Cookie",
                    f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
                    + ("; Secure" if os.environ.get("LITTLELENS_COOKIE_SECURE") == "1" else ""),
                )],
            )
            return
        if path == "/api/reviews":
            user = self.client_session()
            if not user:
                self.send_json(401, {"error": "Please sign in to save a review."})
                return
            try:
                payload = self.read_json()
            except ValueError as error:
                self.send_json(400, {"error": str(error)})
                return
            title_key = str(payload.get("titleKey", "")).strip()
            title_type, separator, title = title_key.partition(":")
            submitted_title = str(payload.get("title", "")).strip()
            score = payload.get("score")
            fit = payload.get("fit")
            comment = str(payload.get("comment", "")).strip()
            if (
                not separator
                or title_type not in TITLE_TYPES
                or not title
                or len(title) > 250
                or submitted_title != title
            ):
                self.send_json(400, {"error": "A valid title is required."})
                return
            if not isinstance(score, int) or isinstance(score, bool) or not 1 <= score <= 5:
                self.send_json(400, {"error": "Choose a rating from one to five stars."})
                return
            if not isinstance(fit, str) or fit not in REVIEW_FITS:
                self.send_json(400, {"error": "Choose an overall fit rating."})
                return
            if not comment or len(comment) > 600:
                self.send_json(400, {"error": "Comments must be between 1 and 600 characters."})
                return
            created_at = int(time.time() * 1000)
            with database_connection() as connection:
                connection.execute(
                    """INSERT INTO reviews (user_id, title_key, title, score, fit, comment, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(user_id, title_key) DO UPDATE SET
                           title = excluded.title,
                           score = excluded.score,
                           fit = excluded.fit,
                           comment = excluded.comment,
                           created_at = excluded.created_at""",
                    (user["id"], title_key, title, score, fit, comment, created_at),
                )
            self.send_json(200, {"review": {
                "title": title,
                "reviewerName": user["username"],
                "score": score,
                "fit": fit,
                "comment": comment,
                "createdAt": created_at,
                "isOwn": True,
            }})
            return
        if self.auth_rate_limited():
            self.send_json(429, {"error": "Too many attempts. Please wait a few minutes and try again."})
            return
        try:
            payload = self.read_json()
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
            return

        if path == "/api/signup":
            username = str(payload.get("username", "")).strip()
            email = str(payload.get("email", "")).strip().lower()
            password = str(payload.get("password", ""))
            if not USERNAME_PATTERN.fullmatch(username):
                self.send_json(400, {"error": "Username must be 3–32 characters and use letters, numbers, dots, underscores, or hyphens."})
                return
            if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
                self.send_json(400, {"error": "Enter a valid email address."})
                return
            if len(password) < 12 or len(password) > 256:
                self.send_json(400, {"error": "Password must be between 12 and 256 characters."})
                return
            salt, password_hash = new_password_material(password)
            try:
                with database_connection() as connection:
                    cursor = connection.execute(
                        "INSERT INTO users (username, email, password_salt, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                        (username, email, salt, password_hash, int(time.time())),
                    )
                    user_id = cursor.lastrowid
            except sqlite3.IntegrityError:
                self.send_json(409, {"error": "That username or email is already registered."})
                return
            self.send_json(201, {"authenticated": True, "username": username}, [("Set-Cookie", self.make_session(user_id))])
            return

        username = str(payload.get("username", "")).strip()
        password = str(payload.get("password", ""))
        if len(username) > 254 or len(password) > 256:
            self.send_json(400, {"error": "Invalid username or password."})
            return
        with database_connection() as connection:
            user = connection.execute(
                """SELECT id, username, email, password_salt, password_hash
                   FROM users WHERE username = ? COLLATE NOCASE""",
                (username,),
            ).fetchone()
        stored_user = None
        if user and not is_placeholder_credential(user["password_salt"], user["password_hash"]):
            salt = bytes(user["password_salt"])
            expected_hash = bytes(user["password_hash"])
        else:
            try:
                stored_user = find_stored_user(username)
            except (OSError, ValueError):
                self.send_json(503, {"error": "The account service is temporarily unavailable."})
                return
            if stored_user:
                salt = bytes.fromhex(stored_user["salt"])
                expected_hash = bytes.fromhex(stored_user["password_hash"])
            else:
                salt = placeholder_salt()
                expected_hash = placeholder_hash()
        password_matches = hmac.compare_digest(hash_password(password, salt), expected_hash)
        if not password_matches:
            self.send_json(401, {"error": "Username or password is incorrect."})
            return
        if stored_user and user and is_placeholder_credential(user["password_salt"], user["password_hash"]):
            with database_connection() as connection:
                connection.execute(
                    "UPDATE users SET password_salt = ?, password_hash = ? WHERE id = ?",
                    (salt, expected_hash, user["id"]),
                )
        elif stored_user and not user:
            try:
                with database_connection() as connection:
                    cursor = connection.execute(
                        """INSERT INTO users (username, email, password_salt, password_hash, created_at)
                           VALUES (?, ?, ?, ?, ?)""",
                        (
                            stored_user["username"],
                            stored_user["email"],
                            salt,
                            expected_hash,
                            int(time.time()),
                        ),
                    )
                    user = {"id": cursor.lastrowid, "username": stored_user["username"]}
            except sqlite3.IntegrityError:
                self.send_json(503, {"error": "The account service is temporarily unavailable."})
                return
        if not user:
            self.send_json(401, {"error": "Username or password is incorrect."})
            return
        self.send_json(200, {"authenticated": True, "username": user["username"]}, [("Set-Cookie", self.make_session(user["id"]))])

    def do_PUT(self):
        if urlsplit(self.path).path != "/api/profile":
            self.send_json(404, {"error": "Not found."})
            return
        if not self.request_is_same_origin():
            self.send_json(403, {"error": "Request origin was rejected."})
            return
        user = self.client_session()
        if not user:
            self.send_json(401, {"error": "Please sign in to save your profile."})
            return
        try:
            payload = self.read_json()
        except ValueError as error:
            self.send_json(400, {"error": str(error)})
            return
        profiles = payload.get("profiles")
        if (
            not isinstance(payload.get("parentAccount"), dict)
            or not isinstance(profiles, list)
            or not profiles
            or len(profiles) > 50
            or not isinstance(payload.get("activeProfile"), str)
            or not isinstance(payload.get("profileSetupComplete"), bool)
        ):
            self.send_json(400, {"error": "Invalid profile data."})
            return
        with database_connection() as connection:
            connection.execute(
                """INSERT INTO user_profiles (user_id, data, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(user_id) DO UPDATE SET
                       data = excluded.data,
                       updated_at = excluded.updated_at""",
                (user["id"], json.dumps(payload, ensure_ascii=False), int(time.time())),
            )
        self.send_json(200, {"saved": True})


def main():
    initialize_database()
    host = os.environ.get("LITTLELENS_HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer((host, port), AuthHandler)
    print(f"Little Lens listening on http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Little Lens.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
