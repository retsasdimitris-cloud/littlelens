import json
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit

from streaming_availability import (
    AvailabilityConfigurationError,
    AvailabilityLookupError,
    get_watch_providers,
)


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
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
            cache_control="public, max-age=3600, stale-while-revalidate=86400",
        )

    def do_POST(self):
        self.send_json(405, {"error": "Method not allowed."}, [("Allow", "GET")])

    def send_json(self, status, payload, headers=(), cache_control="no-store"):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)
