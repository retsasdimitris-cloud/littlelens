import hashlib
import http.cookies
import json
import logging
import os
import re
import secrets
import time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

import psycopg
from psycopg.rows import dict_row

from credential_store import (
    find_user as find_stored_user,
    hash_password,
    is_placeholder_credential,
    new_password_material,
    placeholder_hash,
    placeholder_salt,
)
import recommender


SESSION_COOKIE = "littlelens_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 7
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,31}$")
EMAIL_PATTERN = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
REVIEW_FITS = {"Not a fit", "Poor fit", "Mixed fit", "Good fit", "Great fit"}
TITLE_TYPES = {"movie", "series", "game", "book", "creator"}

DB_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS users (
        id BIGSERIAL PRIMARY KEY,
        username TEXT NOT NULL,
        email TEXT NOT NULL,
        password_salt BYTEA NOT NULL,
        password_hash BYTEA NOT NULL,
        created_at BIGINT NOT NULL
    )""",
    "CREATE UNIQUE INDEX IF NOT EXISTS users_username_lower ON users (lower(username))",
    "CREATE UNIQUE INDEX IF NOT EXISTS users_email_lower ON users (lower(email))",
    """CREATE TABLE IF NOT EXISTS sessions (
        token_hash TEXT PRIMARY KEY,
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        expires_at BIGINT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at)",
    """CREATE TABLE IF NOT EXISTS reviews (
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        title_key TEXT NOT NULL,
        title TEXT NOT NULL,
        score INTEGER NOT NULL CHECK(score BETWEEN 1 AND 5),
        fit TEXT NOT NULL CHECK(fit IN ('Not a fit', 'Poor fit', 'Mixed fit', 'Good fit', 'Great fit')),
        comment TEXT NOT NULL CHECK(length(comment) BETWEEN 1 AND 600),
        created_at BIGINT NOT NULL,
        PRIMARY KEY (user_id, title_key)
    )""",
    "CREATE INDEX IF NOT EXISTS reviews_by_title ON reviews(title_key, created_at)",
    """CREATE TABLE IF NOT EXISTS user_profiles (
        user_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        data JSONB NOT NULL CHECK(jsonb_typeof(data) = 'object'),
        updated_at BIGINT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS auth_attempts (
        address_hash TEXT NOT NULL,
        attempted_at DOUBLE PRECISION NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS auth_attempts_recent ON auth_attempts(address_hash, attempted_at)",
)


def connect_database():
    database_url = os.environ.get("POSTGRES_URL") or os.environ.get("DATABASE_URL")
    if not database_url:
        raise AccountStorageError(
            "Sign-in needs a database. In Vercel, connect a free Neon Postgres database so POSTGRES_URL is set, then redeploy."
        )
    return psycopg.connect(database_url, row_factory=dict_row)


def ensure_schema():
    with connect_database() as connection:
        with connection.cursor() as cursor:
            for statement in DB_SCHEMA:
                cursor.execute(statement)


class ApiResponse(Exception):
    def __init__(self, status, payload, headers=()):
        self.status = status
        self.payload = payload
        self.headers = headers


class AccountStorageError(RuntimeError):
    pass


def respond(status, payload, headers=()):
    raise ApiResponse(status, payload, headers)


def json_response(handler, status, payload, headers=()):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    for name, value in headers:
        handler.send_header(name, value)
    handler.end_headers()
    handler.wfile.write(body)


def read_json(handler):
    if handler.headers.get_content_type() != "application/json":
        respond(400, {"error": "Send account details as JSON."})
    try:
        length = int(handler.headers.get("Content-Length", "0"))
    except ValueError:
        respond(400, {"error": "Invalid request body."})
    if length < 1 or length > 65536:
        respond(400, {"error": "Invalid request body."})
    try:
        payload = json.loads(handler.rfile.read(length))
    except (json.JSONDecodeError, UnicodeDecodeError):
        respond(400, {"error": "Invalid request body."})
    if not isinstance(payload, dict):
        respond(400, {"error": "Invalid request body."})
    return payload


def request_is_same_origin(handler):
    origin = handler.headers.get("Origin")
    if not origin:
        return True
    parsed_origin = urlsplit(origin)
    return parsed_origin.scheme in {"http", "https"} and parsed_origin.netloc == handler.headers.get("Host")


def session_cookie(token, max_age=SESSION_MAX_AGE):
    return (
        f"{SESSION_COOKIE}={token}; Path=/; HttpOnly; Secure; "
        f"SameSite=Lax; Max-Age={max_age}"
    )


def make_session(user_id):
    token = secrets.token_urlsafe(32)
    token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
    now = int(time.time())
    with connect_database() as connection:
        with connection.cursor() as cursor:
            cursor.execute("DELETE FROM sessions WHERE expires_at <= %s", (now,))
            cursor.execute(
                "INSERT INTO sessions (token_hash, user_id, expires_at) VALUES (%s, %s, %s)",
                (token_hash, user_id, now + SESSION_MAX_AGE),
            )
    return session_cookie(token)


def client_session(handler):
    cookie = http.cookies.SimpleCookie()
    try:
        cookie.load(handler.headers.get("Cookie", ""))
    except http.cookies.CookieError:
        return None
    morsel = cookie.get(SESSION_COOKIE)
    if morsel is None:
        return None
    token_hash = hashlib.sha256(morsel.value.encode("ascii", errors="ignore")).hexdigest()
    with connect_database() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT users.id, users.username
                   FROM sessions JOIN users ON users.id = sessions.user_id
                   WHERE sessions.token_hash = %s AND sessions.expires_at > %s""",
                (token_hash, int(time.time())),
            )
            return cursor.fetchone()


def auth_rate_limited(handler):
    address = handler.headers.get("x-real-ip") or handler.headers.get("x-forwarded-for", "").split(",", 1)[0].strip()
    if not address:
        address = "unknown"
    address_hash = hashlib.sha256(address.encode("utf-8")).hexdigest()
    now = time.time()
    with connect_database() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (address_hash,))
            cursor.execute(
                "DELETE FROM auth_attempts WHERE address_hash = %s AND attempted_at <= %s",
                (address_hash, now - 600),
            )
            cursor.execute("SELECT COUNT(*) AS count FROM auth_attempts WHERE address_hash = %s", (address_hash,))
            if cursor.fetchone()["count"] >= 10:
                return True
            cursor.execute(
                "INSERT INTO auth_attempts (address_hash, attempted_at) VALUES (%s, %s)",
                (address_hash, now),
            )
    return False


def get_session(handler):
    user = client_session(handler)
    respond(200, {"authenticated": bool(user), "username": user["username"] if user else None})


def get_profile(handler):
    user = client_session(handler)
    if not user:
        respond(401, {"error": "Please sign in to view your profile."})
    with connect_database() as connection:
        with connection.cursor() as cursor:
            cursor.execute("SELECT data FROM user_profiles WHERE user_id = %s", (user["id"],))
            row = cursor.fetchone()
    respond(200, {"profile": row["data"] if row else None})


def get_recommendations(handler):
    user = client_session(handler)
    if not user:
        respond(401, {"error": "Please sign in to view recommendations."})
    try:
        active_profile_id = parse_qs(urlsplit(handler.path).query).get(
            "profile_id", [None]
        )[0]
        with connect_database() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT data FROM user_profiles WHERE user_id = %s",
                    (user["id"],),
                )
                profile_row = cursor.fetchone()
                cursor.execute(
                    "SELECT title, score FROM reviews WHERE user_id = %s",
                    (user["id"],),
                )
                rating_rows = cursor.fetchall()
        profile_data = profile_row["data"] if profile_row else None
        ratings = {row["title"]: row["score"] for row in rating_rows}
        recommendations = recommender.get_profile_recommendations(
            profile_data,
            ratings,
            top_n=5,
            active_profile_id=active_profile_id,
        )
    except recommender.RecommendationProfileError as error:
        respond(409, {"error": str(error)})
    except Exception:
        logging.exception("Recommendations endpoint failed")
        respond(500, {"error": "Recommendations could not be loaded."})
    respond(200, {"recommendations": recommendations})


def save_profile(handler):
    user = client_session(handler)
    if not user:
        respond(401, {"error": "Please sign in to save your profile."})
    payload = read_json(handler)
    profiles = payload.get("profiles")
    if (
        not isinstance(payload.get("parentAccount"), dict)
        or not isinstance(profiles, list)
        or not profiles
        or len(profiles) > 50
        or not isinstance(payload.get("activeProfile"), str)
        or not isinstance(payload.get("profileSetupComplete"), bool)
    ):
        respond(400, {"error": "Invalid profile data."})
    with connect_database() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO user_profiles (user_id, data, updated_at)
                   VALUES (%s, %s::jsonb, %s)
                   ON CONFLICT(user_id) DO UPDATE SET
                       data = EXCLUDED.data,
                       updated_at = EXCLUDED.updated_at""",
                (user["id"], json.dumps(payload, ensure_ascii=False), int(time.time())),
            )
    respond(200, {"saved": True})


def get_reviews(handler):
    user = client_session(handler)
    if not user:
        respond(401, {"error": "Please sign in to view reviews."})
    title_key = parse_qs(urlsplit(handler.path).query).get("title_key", [""])[0]
    title_type, separator, title = title_key.partition(":")
    if not separator or title_type not in TITLE_TYPES or not title or len(title) > 250:
        respond(400, {"error": "A valid title is required."})
    with connect_database() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT reviews.title, reviews.score, reviews.fit, reviews.comment,
                          reviews.created_at, users.username
                   FROM reviews JOIN users ON users.id = reviews.user_id
                   WHERE reviews.title_key = %s
                   ORDER BY reviews.created_at DESC, users.username""",
                (title_key,),
            )
            rows = cursor.fetchall()
    reviews = [{
        "title": row["title"],
        "reviewerName": row["username"],
        "score": row["score"],
        "fit": row["fit"],
        "comment": row["comment"],
        "createdAt": row["created_at"],
        "isOwn": row["username"].casefold() == user["username"].casefold(),
    } for row in rows]
    respond(200, {"reviews": reviews})


def get_review_summaries(handler):
    user = client_session(handler)
    if not user:
        respond(401, {"error": "Please sign in to view review ratings."})
    with connect_database() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT title_key, AVG(score) AS average_score, COUNT(*) AS review_count
                   FROM reviews
                   GROUP BY title_key"""
            )
            rows = cursor.fetchall()
    summaries = {
        row["title_key"]: {
            "average": float(row["average_score"]),
            "count": row["review_count"],
        }
        for row in rows
    }
    respond(200, {"summaries": summaries})


def logout(handler):
    cookie = http.cookies.SimpleCookie()
    try:
        cookie.load(handler.headers.get("Cookie", ""))
    except http.cookies.CookieError:
        cookie = http.cookies.SimpleCookie()
    morsel = cookie.get(SESSION_COOKIE)
    if morsel:
        token_hash = hashlib.sha256(morsel.value.encode("ascii", errors="ignore")).hexdigest()
        with connect_database() as connection:
            with connection.cursor() as cursor:
                cursor.execute("DELETE FROM sessions WHERE token_hash = %s", (token_hash,))
    respond(200, {"authenticated": False}, [("Set-Cookie", session_cookie("", 0))])


def signup(handler):
    if auth_rate_limited(handler):
        respond(429, {"error": "Too many attempts. Please wait a few minutes and try again."})
    payload = read_json(handler)
    username = str(payload.get("username", "")).strip()
    email = str(payload.get("email", "")).strip().lower()
    password = str(payload.get("password", ""))
    if not USERNAME_PATTERN.fullmatch(username):
        respond(400, {"error": "Username must be 3–32 characters and use letters, numbers, dots, underscores, or hyphens."})
    if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
        respond(400, {"error": "Enter a valid email address."})
    if len(password) < 12 or len(password) > 256:
        respond(400, {"error": "Password must be between 12 and 256 characters."})
    salt, password_hash = new_password_material(password)
    try:
        with connect_database() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """INSERT INTO users (username, email, password_salt, password_hash, created_at)
                       VALUES (%s, %s, %s, %s, %s) RETURNING id""",
                    (username, email, salt, password_hash, int(time.time())),
                )
                user_id = cursor.fetchone()["id"]
    except psycopg.errors.UniqueViolation:
        respond(409, {"error": "That username or email is already registered."})
    respond(201, {"authenticated": True, "username": username}, [("Set-Cookie", make_session(user_id))])


def login(handler):
    if auth_rate_limited(handler):
        respond(429, {"error": "Too many attempts. Please wait a few minutes and try again."})
    payload = read_json(handler)
    username = str(payload.get("username", "")).strip()
    password = str(payload.get("password", ""))
    if len(username) > 254 or len(password) > 256:
        respond(400, {"error": "Invalid username or password."})
    with connect_database() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT id, username, email, password_salt, password_hash
                   FROM users WHERE lower(username) = lower(%s)""",
                (username,),
            )
            user = cursor.fetchone()
    stored_user = None
    if user and not is_placeholder_credential(user["password_salt"], user["password_hash"]):
        salt = bytes(user["password_salt"])
        expected_hash = bytes(user["password_hash"])
    else:
        try:
            stored_user = find_stored_user(username)
        except (OSError, ValueError):
            respond(503, {"error": "The account service is temporarily unavailable."})
        if stored_user:
            salt = bytes.fromhex(stored_user["salt"])
            expected_hash = bytes.fromhex(stored_user["password_hash"])
        else:
            salt = placeholder_salt()
            expected_hash = placeholder_hash()
    password_matches = secrets.compare_digest(hash_password(password, salt), expected_hash)
    if not password_matches:
        respond(401, {"error": "Username or password is incorrect."})
    if stored_user and user and is_placeholder_credential(user["password_salt"], user["password_hash"]):
        with connect_database() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE users SET password_salt = %s, password_hash = %s WHERE id = %s",
                    (salt, expected_hash, user["id"]),
                )
    elif stored_user and not user:
        try:
            with connect_database() as connection:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """INSERT INTO users (username, email, password_salt, password_hash, created_at)
                           VALUES (%s, %s, %s, %s, %s) RETURNING id, username""",
                        (
                            stored_user["username"],
                            stored_user["email"],
                            salt,
                            expected_hash,
                            int(time.time()),
                        ),
                    )
                    user = cursor.fetchone()
        except psycopg.errors.UniqueViolation:
            respond(503, {"error": "The account service is temporarily unavailable."})
    if not user:
        respond(401, {"error": "Username or password is incorrect."})
    respond(200, {"authenticated": True, "username": user["username"]}, [("Set-Cookie", make_session(user["id"]))])


def save_review(handler):
    user = client_session(handler)
    if not user:
        respond(401, {"error": "Please sign in to save a review."})
    payload = read_json(handler)
    title_key = str(payload.get("titleKey", "")).strip()
    title_type, separator, title = title_key.partition(":")
    submitted_title = str(payload.get("title", "")).strip()
    score = payload.get("score")
    fit = payload.get("fit")
    comment = str(payload.get("comment", "")).strip()
    if not separator or title_type not in TITLE_TYPES or not title or len(title) > 250 or submitted_title != title:
        respond(400, {"error": "A valid title is required."})
    if not isinstance(score, int) or isinstance(score, bool) or not 1 <= score <= 5:
        respond(400, {"error": "Choose a rating from one to five stars."})
    if not isinstance(fit, str) or fit not in REVIEW_FITS:
        respond(400, {"error": "Choose an overall fit rating."})
    if not comment or len(comment) > 600:
        respond(400, {"error": "Comments must be between 1 and 600 characters."})
    created_at = int(time.time() * 1000)
    with connect_database() as connection:
        with connection.cursor() as cursor:
            cursor.execute(
                """INSERT INTO reviews (user_id, title_key, title, score, fit, comment, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT(user_id, title_key) DO UPDATE SET
                       title = EXCLUDED.title,
                       score = EXCLUDED.score,
                       fit = EXCLUDED.fit,
                       comment = EXCLUDED.comment,
                       created_at = EXCLUDED.created_at""",
                (user["id"], title_key, title, score, fit, comment, created_at),
            )
    respond(200, {"review": {
        "title": title,
        "reviewerName": user["username"],
        "score": score,
        "fit": fit,
        "comment": comment,
        "createdAt": created_at,
        "isOwn": True,
    }})


def dispatch(handler, route, method):
    if method == "POST" and route not in {"login", "signup", "logout", "reviews"}:
        respond(404, {"error": "Not found."})
    if method == "PUT" and route != "profile":
        respond(404, {"error": "Not found."})
    if method == "GET" and route not in {
        "session", "profile", "reviews", "review-summaries", "recommendations"
    }:
        respond(404, {"error": "Not found."})
    if method in {"POST", "PUT"} and not request_is_same_origin(handler):
        respond(403, {"error": "Request origin was rejected."})
    ensure_schema()
    if method == "GET":
        {
            "session": get_session,
            "profile": get_profile,
            "reviews": get_reviews,
            "review-summaries": get_review_summaries,
            "recommendations": get_recommendations,
        }[route](handler)
    elif method == "PUT":
        save_profile(handler)
    elif route == "logout":
        logout(handler)
    elif route == "signup":
        signup(handler)
    elif route == "login":
        login(handler)
    else:
        save_review(handler)


def create_handler(route):
    class RequestHandler(BaseHTTPRequestHandler):
        def send_error(self, code, message=None, explain=None):
            payload = {"error": "Method not allowed." if code == 501 else "Invalid request."}
            json_response(self, code, payload)

        def _dispatch(self, method):
            try:
                dispatch(self, route, method)
            except ApiResponse as response:
                json_response(self, response.status, response.payload, response.headers)
            except AccountStorageError as error:
                json_response(self, 503, {"error": str(error)})
            except Exception:
                logging.exception("Account API request failed for %s", route)
                json_response(self, 500, {"error": "The account service is temporarily unavailable."})

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def do_PUT(self):
            self._dispatch("PUT")

    return RequestHandler
