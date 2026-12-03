import json
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlparse

from streaming_availability import (
    AvailabilityConfigurationError,
    AvailabilityLookupError,
    get_watch_providers,
)


class MockResponse:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self):
        return self.payload


class StreamingAvailabilityTests(unittest.TestCase):
    @patch.dict(os.environ, {"TMDB_API_KEY": "test-key"})
    @patch("streaming_availability.urlopen")
    def test_returns_us_providers_grouped_by_availability(self, urlopen):
        urlopen.side_effect = [
            MockResponse({"results": [
                {"id": 10, "title": "Finding Nemo", "popularity": 1},
                {"id": 11, "title": "Finding Nemo 2", "popularity": 2},
            ]}),
            MockResponse({"results": {"US": {
                "flatrate": [{"provider_name": "Disney Plus"}],
                "rent": [{"provider_name": "Apple TV"}],
                "link": "https://www.themoviedb.org/movie/10/watch?locale=US",
            }}}),
        ]

        result = get_watch_providers("Finding Nemo", "movie")

        self.assertEqual(result["providers"], {
            "flatrate": ["Disney Plus"],
            "rent": ["Apple TV"],
        })
        self.assertEqual(result["link"], "https://www.themoviedb.org/movie/10/watch?locale=US")
        self.assertIn("/3/movie/10/watch/providers", urlopen.call_args_list[1].args[0].full_url)
        self.assertIn("region=US", urlopen.call_args_list[0].args[0].full_url)
        self.assertEqual(
            urlparse(urlopen.call_args_list[0].args[0].full_url).hostname,
            "api.themoviedb.org",
        )

    @patch.dict(os.environ, {"TMDB_API_KEY": "test-key"})
    @patch("streaming_availability.urlopen")
    def test_does_not_match_unrelated_titles(self, urlopen):
        urlopen.return_value = MockResponse({"results": [
            {"id": 12, "title": "Finding Nemo 2", "popularity": 100},
        ]})

        result = get_watch_providers("Finding Nemo", "movie")

        self.assertEqual(result, {"providers": {}, "link": None})
        urlopen.assert_called_once()

    @patch.dict(os.environ, {}, clear=True)
    def test_requires_server_side_tmdb_key(self):
        with self.assertRaises(AvailabilityConfigurationError):
            get_watch_providers("Finding Nemo", "movie")

    @patch.dict(os.environ, {"TMDB_API_KEY": "test-key"})
    @patch("streaming_availability.urlopen", side_effect=TimeoutError)
    def test_reports_upstream_errors(self, urlopen):
        with self.assertRaises(AvailabilityLookupError):
            get_watch_providers("Finding Nemo", "movie")

    def test_rejects_unsupported_media_types(self):
        with self.assertRaises(ValueError):
            get_watch_providers("The Wild Robot", "book")


if __name__ == "__main__":
    unittest.main()
