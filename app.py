import json
import mimetypes
from pathlib import Path
from urllib.parse import parse_qs, unquote


ROOT = Path(__file__).resolve().parent
ACCOUNT_ROUTES = {
    "session": {"GET"},
    "profile": {"GET", "PUT"},
    "reviews": {"GET", "POST"},
    "review-summaries": {"GET"},
    "recommendations": {"GET"},
    "login": {"POST"},
    "signup": {"POST"},
    "logout": {"POST"},
}
BLOCKED_NAMES = {
    "users.json",
    "users.json.lock",
    "littlelens.sqlite3",
    "littlelens.sqlite3-shm",
    "littlelens.sqlite3-wal",
    "requirements.txt",
    "vercel.json",
}
BLOCKED_SUFFIXES = {".py", ".pyc", ".sqlite", ".sqlite3", ".db"}


class HeaderMap:
    def __init__(self, environ):
        self._values = {}
        content_type = environ.get("CONTENT_TYPE")
        if content_type:
            self._values["content-type"] = content_type
        content_length = environ.get("CONTENT_LENGTH")
        if content_length:
            self._values["content-length"] = content_length
        for key, value in environ.items():
            if key.startswith("HTTP_"):
                self._values[key[5:].replace("_", "-").lower()] = value

    def get(self, name, default=None):
        return self._values.get(name.lower(), default)

    def get_content_type(self):
        return self.get("content-type", "").split(";", 1)[0].strip()


def json_bytes(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def start_json(start_response, status, payload, extra_headers=()):
    body = json_bytes(payload)
    headers = [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "no-store"),
        ("X-Content-Type-Options", "nosniff"),
        *extra_headers,
    ]
    start_response(status, headers)
    return [body]


def status_line(code):
    reasons = {200: "OK", 201: "Created", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed", 409: "Conflict", 429: "Too Many Requests", 500: "Internal Server Error", 502: "Bad Gateway", 503: "Service Unavailable"}
    return f"{code} {reasons.get(code, 'Error')}"


def is_private_file(path):
    if path.name in BLOCKED_NAMES or path.suffix in BLOCKED_SUFFIXES or path.name.endswith((".sqlite3-shm", ".sqlite3-wal")):
        return True
    private_roots = [ROOT / "data", ROOT / "tests", ROOT / ".git", ROOT / ".github", ROOT / "__pycache__"]
    for private_root in private_roots:
        try:
            path.relative_to(private_root.resolve())
        except ValueError:
            continue
        return True
    return False


def serve_static(environ, start_response):
    request_path = unquote(environ.get("PATH_INFO") or "/")
    if request_path.endswith("/"):
        request_path += "index.html"
    relative = request_path.lstrip("/")
    candidate = (ROOT / relative).resolve()
    try:
        candidate.relative_to(ROOT)
    except ValueError:
        return start_json(start_response, "404 Not Found", {"error": "Not found."})
    if not candidate.is_file() or is_private_file(candidate):
        return start_json(start_response, "404 Not Found", {"error": "Not found."})
    body = candidate.read_bytes()
    content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
    if content_type.startswith("text/") or content_type in {"application/javascript", "application/json"}:
        content_type += "; charset=utf-8"
    start_response("200 OK", [
        ("Content-Type", content_type),
        ("Content-Length", str(len(body))),
        ("X-Content-Type-Options", "nosniff"),
    ])
    return [body]


def serve_availability(environ, start_response):
    from streaming_availability import (
        AvailabilityConfigurationError,
        AvailabilityLookupError,
        get_watch_providers,
    )

    query = parse_qs(environ.get("QUERY_STRING", ""))
    media_type = query.get("type", [""])[0]
    title = query.get("title", [""])[0].strip()
    if media_type not in {"movie", "series"} or not title or len(title) > 250:
        return start_json(start_response, "400 Bad Request", {"error": "A valid film or series title is required."})
    try:
        availability = get_watch_providers(title, media_type)
    except AvailabilityConfigurationError as error:
        return start_json(start_response, "503 Service Unavailable", {"error": str(error)})
    except AvailabilityLookupError as error:
        return start_json(start_response, "502 Bad Gateway", {"error": str(error)})
    body = json_bytes(availability)
    start_response("200 OK", [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Content-Length", str(len(body))),
        ("Cache-Control", "public, max-age=3600, stale-while-revalidate=86400"),
        ("X-Content-Type-Options", "nosniff"),
    ])
    return [body]


def serve_account(environ, start_response, route, method):
    import auth_backend

    class RequestAdapter:
        def __init__(self):
            self.path = environ.get("PATH_INFO") or "/"
            query = environ.get("QUERY_STRING")
            if query:
                self.path = f"{self.path}?{query}"
            self.headers = HeaderMap(environ)
            try:
                length = int(environ.get("CONTENT_LENGTH") or "0")
            except ValueError:
                length = 0
            self.rfile = environ["wsgi.input"]
            self._length = length

        def read_body(self):
            if self._length:
                return self.rfile.read(self._length)
            return b""

    adapter = RequestAdapter()

    class BodyReader:
        def __init__(self, stream, length):
            self.stream = stream
            self.length = length

        def read(self, size=-1):
            if size is None or size < 0:
                size = self.length
            return self.stream.read(size)

    adapter.rfile = BodyReader(adapter.rfile, adapter._length)
    try:
        auth_backend.dispatch(adapter, route, method)
    except auth_backend.ApiResponse as response:
        return start_json(start_response, status_line(response.status), response.payload, response.headers)
    except auth_backend.AccountStorageError as error:
        return start_json(start_response, "503 Service Unavailable", {"error": str(error)})
    except Exception:
        return start_json(start_response, "500 Internal Server Error", {"error": "The account service is temporarily unavailable."})
    return start_json(start_response, "500 Internal Server Error", {"error": "The account service is temporarily unavailable."})


def app(environ, start_response):
    try:
        method = environ.get("REQUEST_METHOD", "GET").upper()
        path = unquote(environ.get("PATH_INFO") or "/")
        if path == "/api" or path.startswith("/api/"):
            route = path[len("/api/"):].strip("/")
            if route == "availability" and method == "GET":
                return serve_availability(environ, start_response)
            if route in ACCOUNT_ROUTES and method in ACCOUNT_ROUTES[route]:
                return serve_account(environ, start_response, route, method)
            return start_json(start_response, "404 Not Found", {"error": "Not found."})
        if method != "GET":
            return start_json(start_response, "405 Method Not Allowed", {"error": "Method not allowed."})
        return serve_static(environ, start_response)
    except Exception as error:
        return start_json(start_response, "500 Internal Server Error", {"error": f"The account server failed to start: {error}"})
