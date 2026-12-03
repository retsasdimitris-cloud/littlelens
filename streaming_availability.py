import json
import os
import re
import unicodedata
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


TMDB_API_URL = "https://api.themoviedb.org/3"
REGION = "US"
PROVIDER_CATEGORIES = ("flatrate", "free", "ads", "rent", "buy")


class AvailabilityConfigurationError(Exception):
    pass


class AvailabilityLookupError(Exception):
    pass


def _request_json(path, params):
    api_key = os.environ.get("TMDB_API_KEY")
    if not api_key:
        raise AvailabilityConfigurationError("Streaming availability is not configured.")
    query = urlencode({**params, "api_key": api_key})
    request = Request(f"{TMDB_API_URL}{path}?{query}", headers={"Accept": "application/json"})
    try:
        with urlopen(request, timeout=10) as response:
            data = json.loads(response.read())
    except (URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as error:
        raise AvailabilityLookupError("Could not retrieve streaming availability.") from error
    if not isinstance(data, dict):
        raise AvailabilityLookupError("The streaming provider returned an invalid response.")
    return data


def _normalize_title(value):
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\W_]+", "", normalized)


def get_watch_providers(title, media_type):
    if media_type not in {"movie", "series"}:
        raise ValueError("Availability is supported for films and series only.")
    if not isinstance(title, str) or not title.strip() or len(title) > 250:
        raise ValueError("A valid title is required.")

    tmdb_type = "movie" if media_type == "movie" else "tv"
    search = _request_json(
        f"/search/{tmdb_type}",
        {
            "query": title.strip(),
            "include_adult": "false",
            "language": "en-US",
            "region": REGION,
        },
    )
    search_results = search.get("results", [])
    if not isinstance(search_results, list):
        raise AvailabilityLookupError("The streaming provider returned an invalid search response.")
    expected_title = _normalize_title(title.strip())
    candidates = [
        result
        for result in search_results
        if isinstance(result, dict)
        and any(
            isinstance(result.get(key), str) and _normalize_title(result[key]) == expected_title
            for key in ("title", "original_title", "name", "original_name")
        )
    ]
    if not candidates:
        return {"providers": {}, "link": None}

    def popularity(result):
        try:
            return float(result.get("popularity", 0))
        except (TypeError, ValueError):
            return 0

    match = max(candidates, key=popularity)
    if not isinstance(match.get("id"), int):
        raise AvailabilityLookupError("The streaming provider returned an invalid title ID.")
    result = _request_json(f"/{tmdb_type}/{match['id']}/watch/providers", {})
    country_results = result.get("results", {})
    if not isinstance(country_results, dict):
        return {"providers": {}, "link": None}
    region_data = country_results.get(REGION, {})
    if not isinstance(region_data, dict):
        return {"providers": {}, "link": None}

    providers = {}
    for category in PROVIDER_CATEGORIES:
        listings = region_data.get(category, [])
        if isinstance(listings, list):
            names = [
                listing["provider_name"]
                for listing in listings
                if isinstance(listing, dict) and isinstance(listing.get("provider_name"), str)
            ]
            if names:
                providers[category] = list(dict.fromkeys(names))
    link = region_data.get("link")
    if not isinstance(link, str) or not link.startswith("https://www.themoviedb.org/"):
        link = None
    return {"providers": providers, "link": link}
