# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Unit tests for optional provider metadata lookup."""

from __future__ import annotations

import inspect
import io
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from media_tool.lookup import (
    EpisodeNotMatched,
    HttpClient,
    HttpTransport,
    LookupCancelled,
    LookupQuery,
    LookupResult,
    LookupService,
    MediaLookupError,
    Provider,
    ProviderMatch,
    ProviderRequestError,
    PublicPageProvider,
    TitleSplit,
    TmdbProvider,
    TvdbProvider,
    _episode_from_table_rows,
    _safe_url,
    _tvdb_identifier,
    create_lookup_service,
    parse_cleaned_title,
    title_similarity,
    unnumbered_title_splits,
)
from media_tool.naming import SourceSkipped, TitleMetadata
from tests.support import ISOLATED_CONFIG_HOME, credential_env


class FakeHttp:
    def __init__(self) -> None:
        self.get_json_calls: list[tuple[str, dict[str, str]]] = []
        self.post_json_calls: list[tuple[str, object, dict[str, str]]] = []
        self.get_text_calls: list[tuple[str, dict[str, str]]] = []
        self.json_handler: Callable[[str, dict[str, str]], Any] | None = None
        self.text_handler: Callable[[str, dict[str, str]], str] | None = None

    def get_json(self, url: str, *, headers=None):
        copied = dict(headers or {})
        self.get_json_calls.append((url, copied))
        if self.json_handler is None:
            raise AssertionError(f"unexpected JSON request: {url}")
        return self.json_handler(url, copied)

    def post_json(self, url: str, payload, *, headers=None):
        copied = dict(headers or {})
        self.post_json_calls.append((url, payload, copied))
        if self.json_handler is None:
            raise AssertionError(f"unexpected POST request: {url}")
        return self.json_handler(url, copied)

    def get_text(self, url: str, *, headers=None):
        copied = dict(headers or {})
        self.get_text_calls.append((url, copied))
        if self.text_handler is None:
            raise AssertionError(f"unexpected text request: {url}")
        return self.text_handler(url, copied)


class FakeProvider(Provider):
    def __init__(
        self,
        name: str,
        *,
        matches=(),
        result: LookupResult | None = None,
        search_error: Exception | None = None,
        detail_error: Exception | None = None,
    ) -> None:
        self.name = name
        self.matches = tuple(matches)
        self.result = result
        self.search_error = search_error
        self.detail_error = detail_error
        self.queries: list[LookupQuery] = []
        self.details_calls: list[tuple[ProviderMatch, LookupQuery]] = []

    def search(self, query: LookupQuery):
        self.queries.append(query)
        if self.search_error is not None:
            raise self.search_error
        return self.matches

    def details(self, match: ProviderMatch, query: LookupQuery):
        self.details_calls.append((match, query))
        if self.detail_error is not None:
            raise self.detail_error
        if self.result is None:
            raise AssertionError("fake provider has no result")
        return self.result


class QueryTests(unittest.TestCase):
    def test_parses_movie_and_tv_titles(self) -> None:
        self.assertEqual(
            parse_cleaned_title("Movie (2020)", "movie"),
            LookupQuery(media_type="movie", title="Movie", year=2020),
        )
        self.assertEqual(
            parse_cleaned_title("Movie", "movie"),
            LookupQuery(media_type="movie", title="Movie"),
        )
        self.assertEqual(
            parse_cleaned_title("Show S01E02", "tv"),
            LookupQuery(
                media_type="tv",
                title="Show",
                season=1,
                episode=2,
            ),
        )
        self.assertEqual(
            parse_cleaned_title(
                "Show (2020) S01E02 - Episode Title",
                "tv",
            ),
            LookupQuery(
                media_type="tv",
                title="Show",
                year=2020,
                season=1,
                episode=2,
                episode_title="Episode Title",
            ),
        )

    def test_parses_four_digit_year_season(self) -> None:
        self.assertEqual(
            parse_cleaned_title("Example Documentary S2026E09 Example Episode", "tv"),
            LookupQuery(
                media_type="tv",
                title="Example Documentary",
                season=2026,
                episode=9,
                episode_title="Example Episode",
            ),
        )

    def test_parses_offline_tv_episode_titles(self) -> None:
        cases = {
            "Example Series S04E01 Home": (1, "Home"),
            "Example Series S04E03 Example Talent": (
                3,
                "Example Talent",
            ),
        }
        for value, (episode, episode_title) in cases.items():
            with self.subTest(value=value):
                self.assertEqual(
                    parse_cleaned_title(value, "tv"),
                    LookupQuery(
                        media_type="tv",
                        title="Example Series",
                        season=4,
                        episode=episode,
                        episode_title=episode_title,
                    ),
                )

        self.assertEqual(
            parse_cleaned_title(
                "Example Series (2020) S04E01 Home",
                "tv",
            ),
            LookupQuery(
                media_type="tv",
                title="Example Series",
                year=2020,
                season=4,
                episode=1,
                episode_title="Home",
            ),
        )

    def test_parses_dated_episode_first_youtube_title(self) -> None:
        self.assertEqual(
            parse_cleaned_title(
                "S13 E28： Example Topic & The Example Bill： "
                "11⧸1⧸26： Example Talk Show "
                "[ExAmPlE0001]",
                "tv",
            ),
            LookupQuery(
                media_type="tv",
                title="Example Talk Show",
                season=13,
                episode=28,
                episode_title="Example Topic & The Example Bill",
            ),
        )

    def test_rejects_invalid_titles(self) -> None:
        with self.assertRaisesRegex(MediaLookupError, "empty"):
            parse_cleaned_title("   ", "movie")
        with self.assertRaisesRegex(MediaLookupError, "SxxEyy"):
            parse_cleaned_title("Show (2020)", "tv")


class TmdbTests(unittest.TestCase):
    def test_searches_and_resolves_movie(self) -> None:
        http = FakeHttp()

        def handler(url, headers):
            self.assertEqual(headers["Authorization"], "Bearer token")
            path = urllib.parse.urlsplit(url).path
            if path == "/3/search/movie":
                return {
                    "results": [
                        {
                            "id": 90004,
                            "title": "Example Movie",
                            "release_date": "1999-03-31",
                            "overview": "An example movie.",
                        }
                    ]
                }
            if path == "/3/movie/90004":
                return {
                    "title": "Example Movie",
                    "release_date": "1999-03-31",
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TmdbProvider(
            read_access_token="token",
            http=http,
        )
        query = LookupQuery("movie", "Example Movie", year=1999)

        matches = provider.search(query)
        result = provider.details(matches[0], query)

        self.assertEqual(matches[0].identifier, "90004")
        self.assertEqual(matches[0].year, 1999)
        self.assertEqual(matches[0].release_date, "1999-03-31")
        self.assertEqual(matches[0].overview, "An example movie.")
        self.assertEqual(result.display_title, "Example Movie (1999)")
        search_url = http.get_json_calls[0][0]
        self.assertIn("year=1999", search_url)
        self.assertIn("include_adult=false", search_url)
        self.assertNotIn("api_key=", search_url)

    def test_reuses_movie_detail_response(self) -> None:
        http = FakeHttp()
        calls = {"movie": 0}

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/3/movie/90004":
                calls["movie"] += 1
                return {
                    "title": "Example Movie",
                    "release_date": "1999-03-31",
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TmdbProvider(api_key="key", http=http)
        match = ProviderMatch("tmdb", "90004", "Example Movie")
        query = LookupQuery("movie", "Example Movie")

        first = provider.details(match, query)
        second = provider.details(match, query)

        self.assertEqual(first, second)
        self.assertEqual(calls["movie"], 1)

    def test_uses_api_key_and_tv_endpoints(self) -> None:
        http = FakeHttp()

        def handler(url, headers):
            self.assertNotIn("Authorization", headers)
            self.assertIn("api_key=secret", url)
            path = urllib.parse.urlsplit(url).path
            if path == "/3/search/tv":
                return {
                    "results": [
                        {
                            "id": 90002,
                            "name": "Example Drama",
                            "first_air_date": "2008-01-20",
                        }
                    ]
                }
            if path == "/3/tv/90002":
                return {
                    "name": "Example Drama",
                    "first_air_date": "2008-01-20",
                }
            if path == "/3/tv/90002/season/1":
                return {
                    "episodes": [
                        {"episode_number": 1, "name": "Pilot"},
                        {"episode_number": 2, "name": "Example Episode Two"},
                    ]
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TmdbProvider(api_key="secret", http=http)
        query = LookupQuery("tv", "Example Drama", year=2008, season=1, episode=2)

        result = provider.details(provider.search(query)[0], query)

        self.assertEqual(
            result.display_title,
            "Example Drama (2008) S01E02 - Example Episode Two",
        )

    def test_retries_tv_search_without_year_for_year_mismatch(self) -> None:
        http = FakeHttp()
        search_queries: list[dict[str, list[str]]] = []

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/3/search/tv":
                parameters = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(url).query
                )
                search_queries.append(parameters)
                if parameters.get("first_air_date_year") == ["1969"]:
                    return {"results": []}
                return {
                    "results": [
                        {
                            "id": 90003,
                            "name": "Example Mystery",
                            "first_air_date": "1970-12-16",
                        }
                    ]
                }
            if path == "/3/tv/90003":
                return {
                    "name": "Example Mystery",
                    "first_air_date": "1970-12-16",
                }
            if path == "/3/tv/90003/season/1":
                return {
                    "episodes": [
                        {"episode_number": 1, "name": "Pilot"},
                    ]
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TmdbProvider(api_key="secret", http=http)
        service = LookupService(
            "tv",
            provider=provider,
            provider_name="tmdb",
            selector=lambda matches: matches[0],
        )
        query = LookupQuery(
            "tv",
            "Example Mystery",
            year=1969,
            season=1,
            episode=1,
        )

        result = service.resolve(query)

        self.assertEqual(
            result.display_title,
            "Example Mystery (1970) S01E01 - Pilot",
        )
        self.assertEqual(len(search_queries), 2)
        self.assertEqual(
            search_queries[0].get("first_air_date_year"),
            ["1969"],
        )
        self.assertNotIn("first_air_date_year", search_queries[1])

    def test_retries_movie_search_without_year_for_year_mismatch(self) -> None:
        http = FakeHttp()
        search_queries: list[dict[str, list[str]]] = []

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/3/search/movie":
                parameters = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(url).query
                )
                search_queries.append(parameters)
                if parameters.get("year") == ["1999"]:
                    return {"results": []}
                return {
                    "results": [
                        {
                            "id": 1,
                            "title": "Movie",
                            "release_date": "2000-01-01",
                        }
                    ]
                }
            if path == "/3/movie/1":
                return {
                    "title": "Movie",
                    "release_date": "2000-01-01",
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TmdbProvider(api_key="secret", http=http)
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
        )
        query = LookupQuery("movie", "Movie", year=1999)

        result = service.resolve(query)

        self.assertEqual(result.display_title, "Movie (2000)")
        self.assertEqual(len(search_queries), 2)
        self.assertEqual(search_queries[0].get("year"), ["1999"])
        self.assertNotIn("year", search_queries[1])

    def test_retries_nonmatching_filtered_search_without_year(self) -> None:
        http = FakeHttp()
        search_queries: list[dict[str, list[str]]] = []

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/3/search/movie":
                parameters = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(url).query
                )
                search_queries.append(parameters)
                if parameters.get("year") == ["1999"]:
                    return {
                        "results": [
                            {
                                "id": 2,
                                "title": "Other Movie",
                                "release_date": "1999-01-01",
                            }
                        ]
                    }
                return {
                    "results": [
                        {
                            "id": 1,
                            "title": "Movie",
                            "release_date": "2000-01-01",
                        }
                    ]
                }
            if path == "/3/movie/1":
                return {
                    "title": "Movie",
                    "release_date": "2000-01-01",
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TmdbProvider(api_key="secret", http=http)
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
        )
        query = LookupQuery("movie", "Movie", year=1999)

        result = service.resolve(query)

        self.assertEqual(result.display_title, "Movie (2000)")
        self.assertEqual(len(search_queries), 2)
        self.assertEqual(search_queries[0].get("year"), ["1999"])
        self.assertNotIn("year", search_queries[1])

    def test_reports_missing_credentials_and_episode(self) -> None:
        provider = TmdbProvider(http=FakeHttp())
        with self.assertRaisesRegex(MediaLookupError, "credentials"):
            provider.search(LookupQuery("movie", "Movie"))

        http = FakeHttp()
        http.json_handler = lambda url, headers: (
            {"name": "Show", "first_air_date": "2020-01-01"}
            if url.endswith("/3/tv/1")
            else {"episodes": []}
        )
        provider = TmdbProvider(api_key="key", http=http)
        with self.assertRaisesRegex(MediaLookupError, "no episode"):
            provider.details(
                ProviderMatch("tmdb", "1", "Show"),
                LookupQuery("tv", "Show", season=1, episode=2),
            )

    def test_accepts_blank_episode_title(self) -> None:
        http = FakeHttp()

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/3/tv/1":
                return {"name": "Show", "first_air_date": "2020-01-01"}
            if path == "/3/tv/1/season/1":
                return {"episodes": [{"episode_number": 1, "name": "  "}]}
            raise AssertionError(path)

        http.json_handler = handler
        provider = TmdbProvider(api_key="key", http=http)

        result = provider.details(
            ProviderMatch("tmdb", "1", "Show"),
            LookupQuery("tv", "Show", season=1, episode=1),
        )

        self.assertIsNone(result.episode_title)
        self.assertEqual(result.display_title, "Show (2020) S01E01")


class TvdbTests(unittest.TestCase):
    def test_logs_in_and_resolves_episode(self) -> None:
        http = FakeHttp()

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/v4/login":
                return {"data": {"token": "jwt"}}
            self.assertEqual(headers["Authorization"], "Bearer jwt")
            if path == "/v4/search":
                return {
                    "data": [
                        {
                            "tvdb_id": "90001",
                            "name": "Example Drama",
                            "year": "2008",
                        }
                    ]
                }
            if path == "/v4/series/90001/extended":
                return {"data": {"name": "Example Drama", "year": "2008"}}
            if path == "/v4/series/90001/episodes/default":
                return {
                    "data": {
                        "episodes": [
                            {
                                "seasonNumber": 1,
                                "number": 1,
                                "name": "Pilot",
                            }
                        ]
                    }
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TvdbProvider(
            api_key="key",
            pin="1234",
            language=None,
            http=http,
        )
        query = LookupQuery("tv", "Example Drama", year=2008, season=1, episode=1)

        result = provider.details(provider.search(query)[0], query)

        self.assertEqual(http.post_json_calls[0][1], {
            "apikey": "key",
            "pin": "1234",
        })
        self.assertEqual(result.display_title, "Example Drama (2008) S01E01 - Pilot")

    def test_lists_every_season_without_a_season_filter(self) -> None:
        http = FakeHttp()

        def handler(url, headers):
            parts = urllib.parse.urlsplit(url)
            if parts.path == "/v4/login":
                return {"data": {"token": "jwt"}}
            if parts.path == "/v4/series/90001/extended":
                return {"data": {"name": "Example Drama", "year": "2008"}}
            if parts.path == "/v4/series/90001/translations/eng":
                return {"data": {"name": "Example Drama"}}
            if parts.path == "/v4/series/90001/episodes/default/eng":
                self.assertNotIn(
                    "season",
                    urllib.parse.parse_qs(parts.query),
                )
                return {
                    "data": {
                        "episodes": [
                            {"seasonNumber": 0, "number": 1, "name": "Extra"},
                            {"seasonNumber": 1, "number": 1, "name": "Pilot"},
                            {"seasonNumber": 2, "number": 3, "name": "Late"},
                            {"seasonNumber": 2, "number": None, "name": "?"},
                        ]
                    }
                }
            raise AssertionError(parts.path)

        http.json_handler = handler
        provider = TvdbProvider(api_key="key", http=http)
        match = ProviderMatch("tvdb", "90001", "Example Drama", 2008)

        episodes = provider.episodes(match)
        again = provider.episodes(match)

        self.assertEqual(
            [result.display_title for result in episodes],
            [
                "Example Drama (2008) S00E01 - Extra",
                "Example Drama (2008) S01E01 - Pilot",
                "Example Drama (2008) S02E03 - Late",
            ],
        )
        self.assertEqual(again, episodes)
        episode_calls = [
            url for url, _ in http.get_json_calls if "/episodes/" in url
        ]
        self.assertEqual(len(episode_calls), 1)

    def test_episode_list_falls_back_to_untranslated(self) -> None:
        http = FakeHttp()

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/v4/login":
                return {"data": {"token": "jwt"}}
            if path == "/v4/series/90001/extended":
                return {"data": {"name": "Example Drama", "year": "2008"}}
            if path == "/v4/series/90001/translations/eng":
                raise ProviderRequestError("missing", status=404)
            if path == "/v4/series/90001/episodes/default/eng":
                raise ProviderRequestError("missing", status=404)
            if path == "/v4/series/90001/episodes/default":
                return {
                    "data": {
                        "episodes": [
                            {"seasonNumber": 1, "number": 1, "name": "Pilot"},
                        ]
                    }
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TvdbProvider(api_key="key", http=http)

        episodes = provider.episodes(
            ProviderMatch("tvdb", "90001", "Example Drama", 2008)
        )

        self.assertEqual(
            [result.display_title for result in episodes],
            ["Example Drama (2008) S01E01 - Pilot"],
        )

    def test_other_providers_cannot_list_episodes(self) -> None:
        provider = TmdbProvider(api_key="key", http=FakeHttp())

        with self.assertRaisesRegex(MediaLookupError, "cannot list"):
            provider.episodes(ProviderMatch("tmdb", "1", "Example Drama"))

    def test_reuses_series_and_season_responses(self) -> None:
        http = FakeHttp()
        calls = {"series": 0, "episodes": 0}

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/v4/login":
                return {"data": {"token": "jwt"}}
            if path == "/v4/series/90001/extended":
                calls["series"] += 1
                return {"data": {"name": "Example Drama", "year": "2008"}}
            if path == "/v4/series/90001/episodes/default":
                calls["episodes"] += 1
                season = int(
                    urllib.parse.parse_qs(
                        urllib.parse.urlsplit(url).query
                    )["season"][0]
                )
                return {
                    "data": {
                        "episodes": [
                            {
                                "seasonNumber": season,
                                "number": 1,
                                "name": f"Season {season}",
                            },
                            {
                                "seasonNumber": season,
                                "number": 2,
                                "name": f"Season {season} Episode 2",
                            },
                        ]
                    }
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TvdbProvider(
            api_key="key",
            language=None,
            http=http,
        )
        match = ProviderMatch("tvdb", "90001", "Example Drama", 2008)

        first = provider.details(
            match,
            LookupQuery("tv", "Example Drama", season=1, episode=1),
        )
        second = provider.details(
            match,
            LookupQuery("tv", "Example Drama", season=1, episode=2),
        )
        third = provider.details(
            match,
            LookupQuery("tv", "Example Drama", season=2, episode=1),
        )

        self.assertEqual(first.episode_title, "Season 1")
        self.assertEqual(second.episode_title, "Season 1 Episode 2")
        self.assertEqual(third.episode_title, "Season 2")
        self.assertEqual(calls, {"series": 1, "episodes": 2})

    def test_follows_and_caches_episode_pagination(self) -> None:
        http = FakeHttp()
        pages: list[int] = []

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/v4/login":
                return {"data": {"token": "jwt"}}
            if path == "/v4/series/90001/extended":
                return {"data": {"name": "Example Drama", "year": "2008"}}
            if path == "/v4/series/90001/episodes/default":
                page = int(
                    urllib.parse.parse_qs(
                        urllib.parse.urlsplit(url).query
                    ).get("page", ["0"])[0]
                )
                pages.append(page)
                if page == 0:
                    return {
                        "data": {
                            "episodes": [
                                {
                                    "seasonNumber": 1,
                                    "number": 1,
                                    "name": "Pilot",
                                }
                            ],
                            "links": {
                                "next": (
                                    "https://api4.thetvdb.com/v4/series/"
                                    "90001/episodes/default"
                                    "?page=1&season=1"
                                )
                            },
                        }
                    }
                return {
                    "data": {
                        "episodes": [
                            {
                                "seasonNumber": 1,
                                "number": 5,
                                "name": "Example Matter",
                            }
                        ],
                        "links": {"next": None},
                    }
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TvdbProvider(
            api_key="key",
            language=None,
            http=http,
        )
        match = ProviderMatch("tvdb", "90001", "Example Drama", 2008)
        query = LookupQuery("tv", "Example Drama", season=1, episode=5)

        first = provider.details(match, query)
        second = provider.details(match, query)

        self.assertEqual(first.episode_title, "Example Matter")
        self.assertEqual(second.episode_title, "Example Matter")
        self.assertEqual(pages, [0, 1])

    def test_rejects_repeated_or_malformed_episode_pagination(self) -> None:
        for next_link in (
            (
                "https://api4.thetvdb.com/v4/series/90001/episodes/default"
                "?page=1&season=1"
            ),
            123,
        ):
            with self.subTest(next_link=next_link):
                http = FakeHttp()
                calls = {"pages": 0}

                def handler(url, headers):
                    path = urllib.parse.urlsplit(url).path
                    if path == "/v4/login":
                        return {"data": {"token": "jwt"}}
                    if path == "/v4/series/90001/extended":
                        return {
                            "data": {"name": "Example Drama", "year": "2008"}
                        }
                    if path == "/v4/series/90001/episodes/default":
                        calls["pages"] += 1
                        return {
                            "data": {
                                "episodes": [
                                    {
                                        "seasonNumber": 1,
                                        "number": 1,
                                        "name": "Pilot",
                                    }
                                ],
                                "links": {"next": next_link},
                            }
                        }
                    raise AssertionError(path)

                http.json_handler = handler
                provider = TvdbProvider(
                    api_key="key",
                    language=None,
                    http=http,
                )
                match = ProviderMatch(
                    "tvdb",
                    "90001",
                    "Example Drama",
                    2008,
                )
                query = LookupQuery(
                    "tv",
                    "Example Drama",
                    season=1,
                    episode=2,
                )

                with self.assertRaisesRegex(
                    ProviderRequestError,
                    "pagination|next page",
                ):
                    provider.details(match, query)

    def test_accepts_blank_episode_title(self) -> None:
        http = FakeHttp()

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/v4/login":
                return {"data": {"token": "jwt"}}
            if path == "/v4/series/90001/extended":
                return {"data": {"name": "Example Drama", "year": "2008"}}
            if path == "/v4/series/90001/episodes/default":
                return {
                    "data": {
                        "episodes": [
                            {
                                "seasonNumber": 1,
                                "number": 1,
                                "name": "",
                            }
                        ]
                    }
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TvdbProvider(
            api_key="key",
            language=None,
            http=http,
        )

        result = provider.details(
            ProviderMatch("tvdb", "90001", "Example Drama", 2008),
            LookupQuery("tv", "Example Drama", season=1, episode=1),
        )

        self.assertIsNone(result.episode_title)
        self.assertEqual(
            result.display_title,
            "Example Drama (2008) S01E01",
        )

    def test_reauthenticates_once_after_401(self) -> None:
        http = FakeHttp()
        calls = {"count": 0}

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/v4/login":
                calls["count"] += 1
                return {"data": {"token": f"token-{calls['count']}"}}
            if calls["count"] == 1:
                raise ProviderRequestError("expired", status=401)
            return {"data": []}

        http.json_handler = handler
        provider = TvdbProvider(
            api_key="key",
            language=None,
            http=http,
        )
        self.assertEqual(provider.search(LookupQuery("tv", "Show")), ())
        self.assertEqual(calls["count"], 2)

    def test_prefers_english_series_and_episode_titles(self) -> None:
        http = FakeHttp()

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/v4/login":
                return {"data": {"token": "jwt"}}
            if path == "/v4/series/90001/extended":
                return {"data": {"name": "Original Series", "year": "2008"}}
            if path == "/v4/series/90001/translations/eng":
                return {"data": {"name": "Example Series"}}
            if path == "/v4/series/90001/episodes/default/eng":
                return {
                    "data": {
                        "episodes": [
                            {
                                "seasonNumber": 1,
                                "number": 1,
                                "name": "First Example Episode",
                            }
                        ]
                    }
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TvdbProvider(api_key="key", http=http)

        result = provider.details(
            ProviderMatch("tvdb", "90001", "Original Series", 2008),
            LookupQuery(
                "tv",
                "Example Series",
                year=2008,
                season=1,
                episode=1,
            ),
        )

        self.assertEqual(
            result.display_title,
            "Example Series (2008) S01E01 - First Example Episode",
        )
        paths = [
            urllib.parse.urlsplit(url).path
            for url, _headers in http.get_json_calls
        ]
        self.assertIn("/v4/series/90001/translations/eng", paths)
        self.assertIn("/v4/series/90001/episodes/default/eng", paths)
        self.assertNotIn("/v4/series/90001/episodes/default", paths)

    def test_falls_back_to_original_titles_without_translations(self) -> None:
        http = FakeHttp()

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/v4/login":
                return {"data": {"token": "jwt"}}
            if path == "/v4/series/90001/extended":
                return {"data": {"name": "Original Drama", "year": "2008"}}
            if path in (
                "/v4/series/90001/translations/eng",
                "/v4/series/90001/episodes/default/eng",
            ):
                raise ProviderRequestError("not found", status=404)
            if path == "/v4/series/90001/episodes/default":
                return {
                    "data": {
                        "episodes": [
                            {
                                "seasonNumber": 1,
                                "number": 1,
                                "name": "Original Episode",
                            }
                        ]
                    }
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TvdbProvider(api_key="key", http=http)

        result = provider.details(
            ProviderMatch("tvdb", "90001", "Original Drama", 2008),
            LookupQuery(
                "tv",
                "Example Drama",
                season=1,
                episode=1,
            ),
        )

        self.assertEqual(
            result.display_title,
            "Original Drama (2008) S01E01 - Original Episode",
        )
        paths = [
            urllib.parse.urlsplit(url).path
            for url, _headers in http.get_json_calls
        ]
        self.assertIn("/v4/series/90001/episodes/default", paths)

    def test_falls_back_to_original_episodes_when_translation_is_empty(
        self,
    ) -> None:
        http = FakeHttp()

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/v4/login":
                return {"data": {"token": "jwt"}}
            if path == "/v4/series/90001/extended":
                return {"data": {"name": "Original Drama", "year": "2008"}}
            if path == "/v4/series/90001/translations/eng":
                return {"data": {"name": "English Drama"}}
            if path == "/v4/series/90001/episodes/default/eng":
                return {"data": {"episodes": []}}
            if path == "/v4/series/90001/episodes/default":
                return {
                    "data": {
                        "episodes": [
                            {
                                "seasonNumber": 1,
                                "number": 1,
                                "name": "Original Episode",
                            }
                        ]
                    }
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TvdbProvider(api_key="key", http=http)

        result = provider.details(
            ProviderMatch("tvdb", "90001", "Original Drama", 2008),
            LookupQuery(
                "tv",
                "Example Drama",
                season=1,
                episode=1,
            ),
        )

        self.assertEqual(
            result.display_title,
            "English Drama (2008) S01E01 - Original Episode",
        )

    def test_caches_missing_series_translation(self) -> None:
        http = FakeHttp()
        calls = {"translations": 0}

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/v4/login":
                return {"data": {"token": "jwt"}}
            if path == "/v4/series/90001/extended":
                return {"data": {"name": "Original Drama", "year": "2008"}}
            if path == "/v4/series/90001/translations/eng":
                calls["translations"] += 1
                raise ProviderRequestError("not found", status=404)
            if path == "/v4/series/90001/episodes/default/eng":
                season = int(
                    urllib.parse.parse_qs(
                        urllib.parse.urlsplit(url).query
                    )["season"][0]
                )
                return {
                    "data": {
                        "episodes": [
                            {
                                "seasonNumber": season,
                                "number": 1,
                                "name": f"Season {season}",
                            }
                        ]
                    }
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TvdbProvider(api_key="key", http=http)
        match = ProviderMatch("tvdb", "90001", "Original Drama", 2008)

        first = provider.details(
            match,
            LookupQuery("tv", "Example Drama", season=1, episode=1),
        )
        second = provider.details(
            match,
            LookupQuery("tv", "Example Drama", season=2, episode=1),
        )

        self.assertEqual(first.title, "Original Drama")
        self.assertEqual(second.title, "Original Drama")
        self.assertEqual(calls["translations"], 1)

    def test_follows_paginated_translated_episodes(self) -> None:
        http = FakeHttp()
        pages: list[int] = []

        def handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/v4/login":
                return {"data": {"token": "jwt"}}
            if path == "/v4/series/90001/extended":
                return {"data": {"name": "Example Drama", "year": "2008"}}
            if path == "/v4/series/90001/translations/eng":
                return {"data": {"name": "Example Drama"}}
            if path == "/v4/series/90001/episodes/default/eng":
                page = int(
                    urllib.parse.parse_qs(
                        urllib.parse.urlsplit(url).query
                    ).get("page", ["0"])[0]
                )
                pages.append(page)
                if page == 0:
                    return {
                        "data": {
                            "episodes": [
                                {
                                    "seasonNumber": 1,
                                    "number": 1,
                                    "name": "Pilot",
                                }
                            ],
                            "links": {
                                "next": (
                                    "https://api4.thetvdb.com/v4/series/"
                                    "90001/episodes/default/eng"
                                    "?page=1&season=1"
                                )
                            },
                        }
                    }
                return {
                    "data": {
                        "episodes": [
                            {
                                "seasonNumber": 1,
                                "number": 5,
                                "name": "English Matter",
                            }
                        ],
                        "links": {"next": None},
                    }
                }
            raise AssertionError(path)

        http.json_handler = handler
        provider = TvdbProvider(api_key="key", http=http)
        match = ProviderMatch("tvdb", "90001", "Example Drama", 2008)
        query = LookupQuery("tv", "Example Drama", season=1, episode=5)

        first = provider.details(match, query)
        second = provider.details(match, query)

        self.assertEqual(first.episode_title, "English Matter")
        self.assertEqual(second.episode_title, "English Matter")
        self.assertEqual(pages, [0, 1])

    def test_paginates_full_translated_pages_without_links(self) -> None:
        http = FakeHttp()
        pages: list[int] = []
        calls = {"original_episodes": 0}
        page_size = 500

        def make_episode(season, number, name):
            return {
                "seasonNumber": season,
                "number": number,
                "name": name,
            }

        def handler(url, headers):
            split = urllib.parse.urlsplit(url)
            path = split.path
            if path == "/v4/login":
                return {"data": {"token": "jwt"}}
            if path == "/v4/series/90001/extended":
                return {"data": {"name": "Original Series", "year": "2008"}}
            if path == "/v4/series/90001/translations/eng":
                return {"data": {"name": "Example Series"}}
            if path == "/v4/series/90001/episodes/default/eng":
                parameters = urllib.parse.parse_qs(split.query)
                page = int(parameters.get("page", ["0"])[0])
                self.assertEqual(parameters.get("season"), ["13"])
                pages.append(page)
                if page == 0:
                    episodes = [
                        make_episode(
                            12,
                            number,
                            f"Earlier Example {number}",
                        )
                        for number in range(1, page_size)
                    ]
                    episodes.append(
                        make_episode(13, 56, "Example Episode 56")
                    )
                    return {"data": {"episodes": episodes}}
                if page == 1:
                    episodes = [
                        make_episode(13, 100, "Example Episode 100")
                    ]
                    episodes.extend(
                        make_episode(
                            14,
                            number,
                            f"Later Example {number}",
                        )
                        for number in range(1, page_size)
                    )
                    return {"data": {"episodes": episodes}}
                if page == 2:
                    return {"data": {"episodes": []}}
                raise AssertionError(page)
            if path == "/v4/series/90001/episodes/default":
                calls["original_episodes"] += 1
                raise AssertionError(
                    "original episodes should not be requested"
                )
            raise AssertionError(path)

        http.json_handler = handler
        provider = TvdbProvider(api_key="key", http=http)
        match = ProviderMatch("tvdb", "90001", "Original Series", 2008)
        query = LookupQuery("tv", "Example Series", season=13, episode=100)

        first = provider.details(match, query)
        second = provider.details(match, query)

        self.assertEqual(first.display_title, (
            "Example Series (2008) S13E100 - Example Episode 100"
        ))
        self.assertEqual(second, first)
        self.assertEqual(pages, [0, 1, 2])
        self.assertEqual(calls["original_episodes"], 0)

    def test_rejects_movie_queries(self) -> None:
        provider = TvdbProvider(api_key="key", http=FakeHttp())
        with self.assertRaisesRegex(MediaLookupError, "TV series only"):
            provider.search(LookupQuery("movie", "Movie"))


class ServiceTests(unittest.TestCase):
    def make_result(self) -> LookupResult:
        return LookupResult("tmdb", "1", "movie", "Movie", 2020)

    def test_exact_match_is_automatic_and_deduplicated(self) -> None:
        provider = FakeProvider(
            "tmdb",
            matches=(ProviderMatch("tmdb", "1", "Movie", 2020),),
            result=self.make_result(),
        )
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
        )

        self.assertEqual(service.resolve_title("Movie (2020)"), "Movie (2020)")
        self.assertEqual(service.resolve_title("Movie (2020)"), "Movie (2020)")
        self.assertEqual(len(provider.queries), 1)

    def test_retains_provider_identity_with_display_title(self) -> None:
        provider = FakeProvider(
            "tmdb",
            matches=(ProviderMatch("tmdb", "90004", "Movie", 2020),),
            result=LookupResult("tmdb", "90004", "movie", "Movie", 2020),
        )
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
        )

        self.assertEqual(
            service.resolve_name("Movie (2020)"),
            TitleMetadata("Movie (2020)", "tmdb", "90004"),
        )

    def test_dated_episode_first_title_reaches_provider(self) -> None:
        provider = FakeProvider(
            "tvdb",
            matches=(
                ProviderMatch(
                    "tvdb",
                    "123",
                    "Example Talk Show",
                    2014,
                ),
            ),
            result=LookupResult(
                "tvdb",
                "123",
                "tv",
                "Example Talk Show",
                2014,
                13,
                28,
                "Example Topic & The Example Bill",
            ),
        )
        service = LookupService(
            "tv",
            provider=provider,
            provider_name="tvdb",
        )

        service.resolve_name(
            "S13 E28： Example Topic & The Example Bill： "
            "11⧸1⧸26： Example Talk Show "
            "[ExAmPlE0001]"
        )

        self.assertEqual(
            provider.queries,
            [
                LookupQuery(
                    media_type="tv",
                    title="Example Talk Show",
                    season=13,
                    episode=28,
                    episode_title="Example Topic & The Example Bill",
                )
            ],
        )

    def test_ambiguous_and_year_conflict_require_selector(self) -> None:
        matches = (
            ProviderMatch("tmdb", "1", "Movie", 1990),
            ProviderMatch("tmdb", "2", "Movie", 2020),
        )
        provider = FakeProvider("tmdb", matches=matches, result=self.make_result())
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
        )
        self.assertEqual(
            service.resolve(LookupQuery("movie", "Movie", year=2020)),
            self.make_result(),
        )
        with self.assertRaisesRegex(MediaLookupError, "ambiguous"):
            service.resolve(LookupQuery("movie", "Movie", year=2000))

        selected = matches[1]
        service.selector = lambda values: selected
        self.assertEqual(
            service.resolve(LookupQuery("movie", "Movie", year=2000)),
            self.make_result(),
        )

    def test_exact_provider_year_wins_over_adjacent_year(self) -> None:
        matches = (
            ProviderMatch("tmdb", "1", "Movie", 2020),
            ProviderMatch("tmdb", "2", "Movie", 2021),
        )
        provider = FakeProvider(
            "tmdb",
            matches=matches,
            result=LookupResult("tmdb", "1", "movie", "Movie", 2020),
        )
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
        )

        service.resolve(LookupQuery("movie", "Movie", year=2020))

        self.assertEqual(provider.details_calls[0][0], matches[0])

    def test_unique_adjacent_tmdb_year_is_automatic(self) -> None:
        match = ProviderMatch("tmdb", "1", "Movie", 2021)
        provider = FakeProvider(
            "tmdb",
            matches=(match,),
            result=LookupResult("tmdb", "1", "movie", "Movie", 2021),
        )
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
        )

        result = service.resolve(LookupQuery("movie", "Movie", year=2020))

        self.assertEqual(result.display_title, "Movie (2021)")
        self.assertEqual(provider.details_calls[0][0], match)

    def test_multiple_adjacent_tmdb_years_require_selector(self) -> None:
        matches = (
            ProviderMatch("tmdb", "1", "Movie", 2019),
            ProviderMatch("tmdb", "2", "Movie", 2021),
        )
        provider = FakeProvider(
            "tmdb",
            matches=matches,
            result=LookupResult("tmdb", "1", "movie", "Movie", 2019),
        )
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
        )
        query = LookupQuery("movie", "Movie", year=2020)

        with self.assertRaisesRegex(MediaLookupError, "ambiguous"):
            service.resolve(query)

        service.selector = lambda values: values[0]
        self.assertEqual(service.resolve(query).display_title, "Movie (2019)")

    def test_tmdb_year_leniency_requires_a_nearby_provider_year(self) -> None:
        for match_year in (2018, None):
            with self.subTest(match_year=match_year):
                match = ProviderMatch("tmdb", "1", "Movie", match_year)
                provider = FakeProvider(
                    "tmdb",
                    matches=(match,),
                    result=LookupResult("tmdb", "1", "movie", "Movie", 2020),
                )
                service = LookupService(
                    "movie",
                    provider=provider,
                    provider_name="tmdb",
                )

                with self.assertRaisesRegex(MediaLookupError, "ambiguous"):
                    service.resolve(LookupQuery("movie", "Movie", year=2020))

    def test_tvdb_does_not_accept_adjacent_year_automatically(self) -> None:
        provider = FakeProvider(
            "tvdb",
            matches=(ProviderMatch("tvdb", "1", "Show", 2021),),
            result=LookupResult(
                "tvdb",
                "1",
                "tv",
                "Show",
                2021,
                season=1,
                episode=1,
                episode_title="Pilot",
            ),
        )
        service = LookupService(
            "tv",
            provider=provider,
            provider_name="tvdb",
        )

        with self.assertRaisesRegex(MediaLookupError, "ambiguous"):
            service.resolve(
                LookupQuery(
                    "tv",
                    "Show",
                    year=2020,
                    season=1,
                    episode=1,
                )
            )

    def test_series_search_and_selection_are_reused_for_episodes(self) -> None:
        matches = (
            ProviderMatch("tvdb", "1", "Show", 2019),
            ProviderMatch("tvdb", "2", "Show", 2020),
        )
        provider = FakeProvider(
            "tvdb",
            matches=matches,
            result=LookupResult(
                "tvdb",
                "2",
                "tv",
                "Show",
                2020,
                season=1,
                episode=1,
                episode_title="Pilot",
            ),
        )
        selector = Mock(return_value=matches[1])
        service = LookupService(
            "tv",
            provider=provider,
            provider_name="tvdb",
            selector=selector,
        )

        first = service.resolve(
            LookupQuery("tv", "Show", year=2021, season=1, episode=1)
        )
        second = service.resolve(
            LookupQuery("tv", "Show", year=2021, season=1, episode=2)
        )
        third = service.resolve(
            LookupQuery("tv", "Show", year=2021, season=2, episode=1)
        )

        self.assertEqual(first, second)
        self.assertEqual(first, third)
        self.assertEqual(len(provider.queries), 1)
        self.assertEqual(len(provider.details_calls), 3)
        selector.assert_called_once_with(matches)

    def test_different_series_use_separate_searches(self) -> None:
        matches = (
            ProviderMatch("tvdb", "1", "Show", 2020),
            ProviderMatch("tvdb", "2", "Other", 2020),
        )
        provider = FakeProvider(
            "tvdb",
            matches=matches,
            result=LookupResult(
                "tvdb",
                "1",
                "tv",
                "Show",
                2020,
                season=1,
                episode=1,
                episode_title="Pilot",
            ),
        )
        service = LookupService(
            "tv",
            provider=provider,
            provider_name="tvdb",
        )

        service.resolve(LookupQuery("tv", "Show", year=2020, season=1, episode=1))
        service.resolve(
            LookupQuery("tv", "Other", year=2020, season=1, episode=1)
        )

        self.assertEqual(len(provider.queries), 2)
        self.assertEqual(
            [match.identifier for match, _ in provider.details_calls],
            ["1", "2"],
        )

    def test_separate_services_do_not_reuse_selections(self) -> None:
        query = LookupQuery("movie", "Movie", year=2020)
        first = LookupResult("tmdb", "1", "movie", "Movie", 2020)
        second = LookupResult("tmdb", "2", "movie", "Movie Two", 2020)
        original = FakeProvider(
            "tmdb",
            matches=(ProviderMatch("tmdb", "1", "Movie", 2020),),
            result=first,
        )
        self.assertEqual(
            LookupService(
                "movie",
                provider=original,
                provider_name="tmdb",
            ).resolve(query),
            first,
        )

        replacement = FakeProvider(
            "tmdb",
            matches=(ProviderMatch("tmdb", "2", "Movie", 2020),),
            result=second,
        )
        service = LookupService(
            "movie",
            provider=replacement,
            provider_name="tmdb",
        )
        self.assertEqual(service.resolve(query), second)
        self.assertEqual(service.resolve(query), second)
        self.assertEqual(len(replacement.queries), 1)

    def test_does_not_create_cache_files_under_xdg_cache_home(self) -> None:
        provider = FakeProvider(
            "tmdb",
            matches=(ProviderMatch("tmdb", "1", "Movie", 2020),),
            result=self.make_result(),
        )
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
        )
        query = LookupQuery("movie", "Movie", year=2020)
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"XDG_CACHE_HOME": directory}):
                self.assertEqual(service.resolve(query), self.make_result())
            self.assertEqual(list(Path(directory).rglob("*")), [])

    def test_selector_cancellation_is_not_treated_as_provider_failure(self) -> None:
        provider = FakeProvider(
            "tmdb",
            matches=(ProviderMatch("tmdb", "1", "Other", 2020),),
            result=self.make_result(),
        )
        fallback = FakeProvider("tmdb-web")
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
            fallback=fallback,
            selector=lambda values: (_ for _ in ()).throw(
                LookupCancelled("cancelled")
            ),
        )
        with self.assertRaisesRegex(LookupCancelled, "cancelled"):
            service.resolve(LookupQuery("movie", "Movie", year=2020))
        self.assertEqual(fallback.queries, [])

    def test_selector_returning_foreign_match_cancels(self) -> None:
        matches = (ProviderMatch("tmdb", "1", "Other", 2020),)
        foreign = ProviderMatch("tmdb", "2", "Foreign", 2020)
        provider = FakeProvider(
            "tmdb",
            matches=matches,
            result=self.make_result(),
        )
        fallback = FakeProvider("tmdb-web")
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
            fallback=fallback,
            selector=lambda values: foreign,
        )

        with self.assertRaisesRegex(
            LookupCancelled,
            "selected lookup match is not in the results",
        ):
            service.resolve(LookupQuery("movie", "Movie", year=2020))
        self.assertEqual(fallback.queries, [])

    def test_falls_back_after_search_or_detail_failure(self) -> None:
        result = LookupResult("tmdb-web", "1", "movie", "Movie", 2020)
        provider = FakeProvider(
            "tmdb",
            matches=(ProviderMatch("tmdb", "1", "Movie", 2020),),
            search_error=MediaLookupError("offline"),
        )
        fallback = FakeProvider(
            "tmdb-web",
            matches=(ProviderMatch("tmdb-web", "1", "Movie", 2020),),
            result=result,
        )
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
            fallback=fallback,
        )
        self.assertEqual(
            service.resolve(LookupQuery("movie", "Movie", year=2020)),
            result,
        )

    def test_falls_back_after_detail_failure(self) -> None:
        result = LookupResult("tmdb-web", "1", "movie", "Movie", 2020)
        provider = FakeProvider(
            "tmdb",
            matches=(ProviderMatch("tmdb", "1", "Movie", 2020),),
            detail_error=MediaLookupError("detail failed"),
        )
        fallback = FakeProvider(
            "tmdb-web",
            matches=(ProviderMatch("tmdb-web", "1", "Movie", 2020),),
            result=result,
        )
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
            fallback=fallback,
        )
        self.assertEqual(
            service.resolve(LookupQuery("movie", "Movie", year=2020)),
            result,
        )
        self.assertEqual(len(fallback.details_calls), 1)

    def test_reports_all_attempt_errors(self) -> None:
        provider = FakeProvider("tmdb", search_error=MediaLookupError("offline"))
        fallback = FakeProvider("tmdb-web", search_error=MediaLookupError("blocked"))
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
            fallback=fallback,
        )
        with self.assertRaisesRegex(MediaLookupError, "offline.*blocked"):
            service.resolve(LookupQuery("movie", "Movie"))

    def test_requires_configuration_without_fallback(self) -> None:
        service = LookupService(
            "movie",
            provider=None,
            provider_name="tmdb",
            configuration_error="missing credentials",
        )
        with self.assertRaisesRegex(MediaLookupError, "missing credentials"):
            service.resolve(LookupQuery("movie", "Movie"))

    def test_caches_failed_searches(self) -> None:
        provider = FakeProvider("tmdb", search_error=MediaLookupError("offline"))
        service = LookupService(
            "movie",
            provider=provider,
            provider_name="tmdb",
        )

        for _ in range(2):
            with self.assertRaisesRegex(MediaLookupError, "offline"):
                service.resolve(LookupQuery("movie", "Movie"))
        self.assertEqual(len(provider.queries), 1)


class CatalogProvider(Provider):
    """A provider whose search and episode lists come from a catalog."""

    name = "tvdb"

    def __init__(
        self,
        series: dict[str, tuple[ProviderMatch, ...]],
        episodes: dict[str, tuple[tuple[int, int, str], ...]],
    ) -> None:
        self.series = series
        self.episode_rows = episodes
        self.searches: list[str] = []
        self.listed: list[str] = []

    def search(self, query: LookupQuery):
        self.searches.append(query.title)
        return self.series.get(query.title.casefold(), ())

    def details(self, match: ProviderMatch, query: LookupQuery):
        raise AssertionError("unnumbered matching must not call details")

    def episodes(self, match: ProviderMatch):
        self.listed.append(match.identifier)
        return tuple(
            LookupResult(
                provider=self.name,
                identifier=match.identifier,
                media_type="tv",
                title=match.title,
                year=match.year,
                season=season,
                episode=episode,
                episode_title=name,
            )
            for season, episode, name in self.episode_rows.get(
                match.identifier, ()
            )
        )


def documentary_catalog() -> CatalogProvider:
    return CatalogProvider(
        series={
            "example docs": (
                ProviderMatch("tvdb", "100", "Example Docs", 1983),
                ProviderMatch("tvdb", "200", "Example Docs (AU)", 1994),
                ProviderMatch("tvdb", "300", "Example Docs Extra", 2001),
            ),
            "example ramble": (
                ProviderMatch("tvdb", "400", "Example Ramble", 2023),
            ),
        },
        episodes={
            "100": (
                (2019, 5, "One in a Thousand"),
                (2019, 6, "The Example’s Way"),
                (2020, 1, "Example Night"),
            ),
            "200": ((1, 1, "Example Night"),),
            "300": ((1, 1, "One in a Thousand"),),
            "400": (
                (1, 9, "Example Game 5"),
                (1, 10, "Example Game 6"),
            ),
        },
    )


class UnnumberedTitleTests(unittest.TestCase):
    def service(
        self,
        provider: Provider,
        episode_selector=None,
    ) -> LookupService:
        return LookupService(
            "tv",
            provider=provider,
            provider_name="tvdb",
            episode_selector=episode_selector,
        )

    def test_splits_offer_both_orders_at_every_dash(self) -> None:
        self.assertEqual(
            unnumbered_title_splits("Example Docs (1983) - Part - Two"),
            (
                TitleSplit("Example Docs", "Part - Two", 1983),
                TitleSplit("Part - Two", "Example Docs (1983)"),
                TitleSplit("Example Docs (1983) - Part", "Two"),
                TitleSplit("Two", "Example Docs (1983) - Part"),
            ),
        )
        self.assertEqual(unnumbered_title_splits("Example Docs"), ())

    def test_similarity_ignores_case_accents_and_punctuation(self) -> None:
        self.assertEqual(
            title_similarity("THE EXAMPLE'S WAY", "The Example’s Way"),
            1.0,
        )
        self.assertEqual(title_similarity("Café & Bar", "cafe and bar"), 1.0)
        self.assertLess(title_similarity("Example Night", "Other Day"), 0.6)

    def test_series_first_title_resolves_by_episode_title(self) -> None:
        provider = documentary_catalog()

        result = self.service(provider).resolve_name(
            "EXAMPLE DOCS - One in a Thousand"
        )

        # "Example Docs Extra" also has the episode, but only a close
        # series name is considered, and "(AU)" is ignored when scoring.
        self.assertEqual(
            result.display_title,
            "Example Docs (1983) S2019E05 - One in a Thousand",
        )
        self.assertEqual(provider.listed, ["100", "200"])

    def test_episode_first_title_resolves_and_series_is_reused(self) -> None:
        provider = documentary_catalog()
        service = self.service(provider)

        first = service.resolve_name("Example Game 6 - Example Ramble")
        second = service.resolve_name("Example Game 5 - Example Ramble")

        self.assertEqual(
            first.display_title,
            "Example Ramble (2023) S01E10 - Example Game 6",
        )
        self.assertEqual(
            second.display_title,
            "Example Ramble (2023) S01E09 - Example Game 5",
        )
        # The second file tries the confirmed series first and stops
        # there, rather than searching its episode title as a series.
        self.assertEqual(
            provider.searches,
            ["Example Game 6", "Example Ramble"],
        )

    def test_fuzzy_episode_match_is_automatic_when_clear(self) -> None:
        result = self.service(documentary_catalog()).resolve_name(
            "Example Docs - The Examples Way"
        )

        self.assertEqual(
            result.display_title,
            "Example Docs (1983) S2019E06 - The Example’s Way",
        )

    def test_ambiguous_episode_is_offered_for_a_choice(self) -> None:
        offered: list[tuple[str, tuple[LookupResult, ...]]] = []

        def choose(title, choices):
            offered.append((title, choices))
            return choices[1]

        result = self.service(documentary_catalog(), choose).resolve_name(
            "Example Docs - Example Night"
        )

        self.assertEqual(len(offered), 1)
        self.assertEqual(
            [choice.display_title for choice in offered[0][1]],
            [
                "Example Docs (1983) S2020E01 - Example Night",
                "Example Docs (AU) (1994) S01E01 - Example Night",
            ],
        )
        self.assertEqual(
            result.display_title,
            "Example Docs (AU) (1994) S01E01 - Example Night",
        )

    def test_declined_choice_skips_and_is_remembered(self) -> None:
        calls: list[str] = []

        def decline(title, choices):
            calls.append(title)
            return

        service = self.service(documentary_catalog(), decline)

        for _ in range(2):
            with self.assertRaises(EpisodeNotMatched) as raised:
                service.resolve_name("Example Docs - Example Night")
            self.assertIsInstance(raised.exception, SourceSkipped)
        self.assertEqual(calls, ["Example Docs - Example Night"])

    def test_ambiguous_without_selector_skips(self) -> None:
        with self.assertRaisesRegex(EpisodeNotMatched, "more than one"):
            self.service(documentary_catalog()).resolve_name(
                "Example Docs - Example Night"
            )

    def test_no_matching_series_or_episode_skips(self) -> None:
        service = self.service(documentary_catalog())

        for title in (
            "Unknown Show - Example Night",
            "Example Docs - Nothing Like It",
            "Example Docs",
        ):
            with self.subTest(title=title):
                with self.assertRaises(EpisodeNotMatched):
                    service.resolve_name(title)

    def test_transport_failure_is_not_a_skip(self) -> None:
        provider = FakeProvider(
            "tvdb",
            search_error=ProviderRequestError("offline", status=503),
        )

        with self.assertRaises(ProviderRequestError):
            self.service(provider).resolve_name("Example Docs - Example Night")

    def test_provider_without_episode_lists_skips_with_reason(self) -> None:
        provider = FakeProvider(
            "tmdb",
            matches=(ProviderMatch("tmdb", "1", "Example Docs", 1983),),
        )

        with self.assertRaisesRegex(EpisodeNotMatched, "cannot list"):
            self.service(provider).resolve_name("Example Docs - Example Night")


class WebFallbackTests(unittest.TestCase):
    TMDB_SEARCH = """
    <html><body>
      <a href="/movie/90004">Example Movie (1999)</a>
      <a href="/movie/90005">Example Movie Reloaded (2003)</a>
    </body></html>
    """
    TMDB_SEARCH_WITH_DATES = """
    <html><body>
      <a href="/movie/90006">
        <h2><span>Example Film</span><span> (Пример Фильма)</span></h2>
      </a>
      <span class="release_date w-full font-light">December  6, 1985</span>
      <a href="/movie/90007">
        <h2><span>Example Film</span><span> (ตัวอย่างภาพยนตร์)</span></h2>
      </a>
      <span class="release_date w-full font-light">August  1, 2021</span>
    </body></html>
    """
    TMDB_MOVIE = """
    <html><head>
      <script type="application/ld+json">
      {"@type": "Movie", "name": "Example Movie", "datePublished": "1999-03-31"}
      </script>
    </head></html>
    """
    TMDB_TV = """
    <html><head>
      <script type="application/ld+json">
      {"@graph": [
        {"@type": "TVSeries", "name": "Show", "startDate": "2020-01-01"},
        {"@type": "TVEpisode", "name": "Pilot", "episodeNumber": 2,
         "partOfSeason": {"seasonNumber": 1}}
      ]}
      </script>
    </head></html>
    """
    TMDB_TV_BLANK_EPISODE = """
    <html><head>
      <script type="application/ld+json">
      {"@graph": [
        {"@type": "TVSeries", "name": "Show", "startDate": "2020-01-01"},
        {"@type": "TVEpisode", "name": "", "episodeNumber": 2,
         "partOfSeason": {"seasonNumber": 1}}
      ]}
      </script>
    </head></html>
    """
    TMDB_MOVIE_CDATA = """
    <html><head>
      <script type="application/ld+json">
      /* <![CDATA[ */
      {"@context": "https://schema.org", "@type": "Movie",
       "name": "Example Film",
       "releasedEvent": [
         {"@type": "PublicationEvent", "startDate": "1985-10-17"}
       ]}
      /* ]]> */
      </script>
    </head></html>
    """
    TMDB_MOVIE_PLAIN_CDATA = """
    <html><head>
      <script type="application/ld+json">
      <![CDATA[
      {"@type": "Movie", "name": "Example Film", "datePublished": "1985"}
      ]]>
      </script>
    </head></html>
    """

    def test_scrapes_static_search_and_json_ld_details(self) -> None:
        http = FakeHttp()

        def text_handler(url, headers):
            path = urllib.parse.urlsplit(url).path
            if path == "/search":
                return self.TMDB_SEARCH
            if path == "/movie/90004":
                return self.TMDB_MOVIE
            raise AssertionError(path)

        http.text_handler = text_handler
        provider = PublicPageProvider("tmdb", "movie", http=http)
        matches = provider.search(LookupQuery("movie", "Example Movie", year=1999))

        self.assertEqual(matches[0].identifier, "90004")
        result = provider.details(matches[0], LookupQuery("movie", "Example Movie"))

        self.assertEqual(result.display_title, "Example Movie (1999)")

    def test_search_results_include_release_years(self) -> None:
        http = FakeHttp()
        http.text_handler = lambda url, headers: self.TMDB_SEARCH_WITH_DATES
        provider = PublicPageProvider("tmdb", "movie", http=http)

        matches = provider.search(LookupQuery("movie", "Example Film"))

        self.assertEqual(
            [(match.identifier, match.year) for match in matches],
            [("90006", 1985), ("90007", 2021)],
        )
        self.assertEqual(
            matches[0].title,
            "Example Film (Пример Фильма)",
        )

    def test_parses_comment_cdata_wrapped_json_ld(self) -> None:
        http = FakeHttp()
        http.text_handler = lambda url, headers: self.TMDB_MOVIE_CDATA
        provider = PublicPageProvider("tmdb", "movie", http=http)

        result = provider.details(
            ProviderMatch("tmdb-web", "90006", "Example Film"),
            LookupQuery("movie", "Example Film"),
        )

        self.assertEqual(result.display_title, "Example Film (1985)")

    def test_parses_plain_cdata_wrapped_json_ld(self) -> None:
        http = FakeHttp()
        http.text_handler = lambda url, headers: self.TMDB_MOVIE_PLAIN_CDATA
        provider = PublicPageProvider("tmdb", "movie", http=http)

        result = provider.details(
            ProviderMatch("tmdb-web", "90006", "Example Film"),
            LookupQuery("movie", "Example Film"),
        )

        self.assertEqual(result.display_title, "Example Film (1985)")

    def test_malformed_json_ld_is_ignored(self) -> None:
        http = FakeHttp()
        http.text_handler = lambda url, headers: """
        <script type="application/ld+json">{"@type": "Movie",</script>
        """
        provider = PublicPageProvider("tmdb", "movie", http=http)

        with self.assertRaisesRegex(MediaLookupError, "no parseable movie"):
            provider.details(
                ProviderMatch("tmdb-web", "1", "Movie"),
                LookupQuery("movie", "Movie"),
            )

    def test_scrapes_tv_episode_json_ld(self) -> None:
        http = FakeHttp()
        http.text_handler = lambda url, headers: self.TMDB_TV
        provider = PublicPageProvider("tmdb", "tv", http=http)
        result = provider.details(
            ProviderMatch("tmdb-web", "1", "Show", 2020),
            LookupQuery("tv", "Show", season=1, episode=2),
        )

        self.assertEqual(result.display_title, "Show (2020) S01E02 - Pilot")

    def test_accepts_blank_web_episode_title(self) -> None:
        http = FakeHttp()
        http.text_handler = lambda url, headers: self.TMDB_TV_BLANK_EPISODE
        provider = PublicPageProvider("tmdb", "tv", http=http)

        result = provider.details(
            ProviderMatch("tmdb-web", "1", "Show", 2020),
            LookupQuery("tv", "Show", season=1, episode=2),
        )

        self.assertIsNone(result.episode_title)
        self.assertEqual(result.display_title, "Show (2020) S01E02")

    def test_javascript_only_or_blocked_pages_yield_no_match(self) -> None:
        http = FakeHttp()
        http.text_handler = lambda url, headers: "<div id='app'></div>"
        provider = PublicPageProvider("tvdb", "tv", http=http)

        self.assertEqual(provider.search(LookupQuery("tv", "Show")), ())
        with self.assertRaisesRegex(MediaLookupError, "no parseable episode"):
            provider.details(
                ProviderMatch("tvdb-web", "show", "Show", 2020),
                LookupQuery("tv", "Show", season=1, episode=1),
            )

    def test_tvdb_search_ignores_navigation_links(self) -> None:
        http = FakeHttp()
        http.text_handler = lambda url, headers: """
        <html><body>
          <a href="/series/create">Add Series</a>
          <a href="/movies/create">Add Movie</a>
          <a href="/series/example-comedy">Example Comedy (1997)</a>
        </body></html>
        """
        provider = PublicPageProvider("tvdb", "tv", http=http)

        matches = provider.search(LookupQuery("tv", "Example Comedy"))

        self.assertEqual(
            matches,
            (
                ProviderMatch(
                    "tvdb-web",
                    "example-comedy",
                    "Example Comedy",
                    1997,
                ),
            ),
        )

    def test_navigation_only_page_never_prompts_for_selection(self) -> None:
        http = FakeHttp()
        http.text_handler = lambda url, headers: """
        <html><body>
          <a href="/series/create">Add Series</a>
        </body></html>
        """
        fallback = PublicPageProvider("tvdb", "tv", http=http)
        selector_calls: list[tuple[ProviderMatch, ...]] = []

        def selector(matches):
            selector_calls.append(matches)
            raise AssertionError("bogus navigation link reached selector")

        service = LookupService(
            "tv",
            provider=None,
            provider_name="tvdb",
            fallback=fallback,
            selector=selector,
        )

        with self.assertRaisesRegex(MediaLookupError, "no match"):
            service.resolve(LookupQuery("tv", "Example Comedy"))
        self.assertEqual(selector_calls, [])

    def test_uses_slugged_tmdb_path_for_details(self) -> None:
        http = FakeHttp()
        http.text_handler = lambda url, headers: self.TMDB_TV
        provider = PublicPageProvider("tmdb", "tv", http=http)
        match = ProviderMatch(
            "tmdb-web",
            "90002",
            "Show",
            2020,
            url_path="/tv/90002-example-show",
        )

        result = provider.details(
            match,
            LookupQuery("tv", "Show", season=1, episode=2),
        )

        self.assertEqual(
            urllib.parse.urlsplit(http.get_text_calls[0][0]).path,
            "/tv/90002-example-show",
        )
        self.assertEqual(result.display_title, "Show (2020) S01E02 - Pilot")

    def test_tvdb_html_table_provides_episode_title(self) -> None:
        http = FakeHttp()
        http.text_handler = lambda url, headers: """
        <html><body><table>
          <tr><th>Episode</th><th>Title</th></tr>
          <tr><td>1</td><td>Pilot</td></tr>
          <tr><td>2</td><td>Example Episode Two</td></tr>
        </table></body></html>
        """
        provider = PublicPageProvider("tvdb", "tv", http=http)
        match = ProviderMatch(
            "tvdb-web",
            "example-drama",
            "Example Drama",
            2008,
        )

        result = provider.details(
            match,
            LookupQuery("tv", "Example Drama", season=1, episode=2),
        )

        self.assertEqual(
            urllib.parse.urlsplit(http.get_text_calls[0][0]).path,
            "/series/example-drama",
        )
        self.assertEqual(
            result.display_title,
            "Example Drama (2008) S01E02 - Example Episode Two",
        )

    def test_rejects_tvdb_movies(self) -> None:
        with self.assertRaisesRegex(MediaLookupError, "TV series only"):
            PublicPageProvider("tvdb", "movie", http=FakeHttp())


class ConfigurationTests(unittest.TestCase):
    def test_factory_reads_credentials_and_builds_fallback(self) -> None:
        with patch.dict(
            os.environ,
            credential_env(
                TMDB_READ_ACCESS_TOKEN="token",
                TMDB_API_KEY="",
                TVDB_API_KEY="",
                TVDB_PIN="",
            ),
            clear=True,
        ):
            service = create_lookup_service(
                "movie",
                "tmdb",
                web_fallback=True,
            )

        self.assertIsNotNone(service.provider)
        self.assertIsNotNone(service.fallback)
        provider = service.provider
        assert isinstance(provider, TmdbProvider)
        self.assertEqual(provider.read_access_token, "token")
        self.assertIsNone(provider.api_key)

    def test_factory_reads_tmdb_credentials_from_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            token_path = Path(directory, "tmdb-token")
            key_path = Path(directory, "tmdb-key")
            token_path.write_text("file-token\n", encoding="utf-8")
            key_path.write_text("file-key\n", encoding="utf-8")
            with patch.dict(
                os.environ,
                credential_env(
                    TMDB_READ_ACCESS_TOKEN="",
                    TMDB_READ_ACCESS_TOKEN_FILE=str(token_path),
                    TMDB_API_KEY="",
                    TMDB_API_KEY_FILE=str(key_path),
                ),
                clear=True,
            ):
                service = create_lookup_service("movie", "tmdb")

        provider = service.provider
        self.assertIsInstance(provider, TmdbProvider)
        assert isinstance(provider, TmdbProvider)
        self.assertEqual(provider.read_access_token, "file-token")
        self.assertEqual(provider.api_key, "file-key")

    def test_factory_reads_tvdb_credentials_from_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            key_path = Path(directory, "tvdb-key")
            pin_path = Path(directory, "tvdb-pin")
            key_path.write_text("file-key\n", encoding="utf-8")
            pin_path.write_text("file-pin\n", encoding="utf-8")
            with patch.dict(
                os.environ,
                credential_env(
                    TVDB_API_KEY="",
                    TVDB_API_KEY_FILE=str(key_path),
                    TVDB_PIN="",
                    TVDB_PIN_FILE=str(pin_path),
                ),
                clear=True,
            ):
                service = create_lookup_service("tv", "tvdb")

        provider = service.provider
        self.assertIsInstance(provider, TvdbProvider)
        assert isinstance(provider, TvdbProvider)
        self.assertEqual(provider.api_key, "file-key")
        self.assertEqual(provider.pin, "file-pin")

    def test_factory_reads_credentials_from_xdg_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_directory = Path(directory, "media-tool")
            config_directory.mkdir()
            (config_directory / "tmdb-read-access-token").write_text(
                "xdg-token\n", encoding="utf-8"
            )
            (config_directory / "tmdb-api-key").write_text(
                "xdg-key\n", encoding="utf-8"
            )
            (config_directory / "tvdb-api-key").write_text(
                "xdg-tvdb-key\n", encoding="utf-8"
            )
            (config_directory / "tvdb-pin").write_text(
                "xdg-pin\n", encoding="utf-8"
            )
            with patch.dict(
                os.environ,
                credential_env(XDG_CONFIG_HOME=directory),
                clear=True,
            ):
                tmdb_service = create_lookup_service("movie", "tmdb")
                tvdb_service = create_lookup_service("tv", "tvdb")

        tmdb_provider = tmdb_service.provider
        self.assertIsInstance(tmdb_provider, TmdbProvider)
        assert isinstance(tmdb_provider, TmdbProvider)
        self.assertEqual(tmdb_provider.read_access_token, "xdg-token")
        self.assertEqual(tmdb_provider.api_key, "xdg-key")

        tvdb_provider = tvdb_service.provider
        self.assertIsInstance(tvdb_provider, TvdbProvider)
        assert isinstance(tvdb_provider, TvdbProvider)
        self.assertEqual(tvdb_provider.api_key, "xdg-tvdb-key")
        self.assertEqual(tvdb_provider.pin, "xdg-pin")

    def test_factory_uses_home_config_when_xdg_config_home_is_unset(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_directory = Path(directory, ".config", "media-tool")
            config_directory.mkdir(parents=True)
            (config_directory / "tmdb-api-key").write_text(
                "home-key\n", encoding="utf-8"
            )
            with patch.dict(
                os.environ,
                # Path.home() reads USERPROFILE on Windows, not HOME.
                credential_env(
                    HOME=directory,
                    USERPROFILE=directory,
                    XDG_CONFIG_HOME=None,
                ),
                clear=True,
            ):
                service = create_lookup_service("movie", "tmdb")

        provider = service.provider
        self.assertIsInstance(provider, TmdbProvider)
        assert isinstance(provider, TmdbProvider)
        self.assertEqual(provider.api_key, "home-key")

    def test_explicit_credential_file_takes_precedence_over_xdg_file(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_directory = Path(directory, "config", "media-tool")
            config_directory.mkdir(parents=True)
            (config_directory / "tmdb-api-key").write_text(
                "xdg-key\n", encoding="utf-8"
            )
            explicit_path = Path(directory, "explicit-key")
            explicit_path.write_text("explicit-key\n", encoding="utf-8")
            with patch.dict(
                os.environ,
                credential_env(
                    XDG_CONFIG_HOME=str(Path(directory, "config")),
                    TMDB_API_KEY_FILE=str(explicit_path),
                ),
                clear=True,
            ):
                service = create_lookup_service("movie", "tmdb")

        provider = service.provider
        self.assertIsInstance(provider, TmdbProvider)
        assert isinstance(provider, TmdbProvider)
        self.assertEqual(provider.api_key, "explicit-key")

    def test_reports_empty_credential_in_xdg_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_directory = Path(directory, "media-tool")
            config_directory.mkdir()
            (config_directory / "tvdb-api-key").write_text(
                " \n\t", encoding="utf-8"
            )
            with patch.dict(
                os.environ,
                credential_env(XDG_CONFIG_HOME=directory),
                clear=True,
            ):
                with self.assertRaisesRegex(MediaLookupError, "is empty"):
                    create_lookup_service("tv", "tvdb")

    def test_direct_credentials_take_precedence_over_files(self) -> None:
        missing = "/nonexistent/media-tool/credential"
        with patch.dict(
            os.environ,
            credential_env(
                TMDB_READ_ACCESS_TOKEN="direct-token",
                TMDB_READ_ACCESS_TOKEN_FILE=missing,
                TMDB_API_KEY="direct-key",
                TMDB_API_KEY_FILE=missing,
            ),
            clear=True,
        ):
            service = create_lookup_service("movie", "tmdb")

        provider = service.provider
        assert isinstance(provider, TmdbProvider)
        self.assertEqual(provider.read_access_token, "direct-token")
        self.assertEqual(provider.api_key, "direct-key")

    def test_tmdb_token_and_key_are_independent(self) -> None:
        missing = "/nonexistent/media-tool/credential"
        with self.subTest(configured="token"):
            with patch.dict(
                os.environ,
                credential_env(
                    TMDB_READ_ACCESS_TOKEN="direct-token",
                    TMDB_API_KEY="",
                    TMDB_API_KEY_FILE=missing,
                ),
                clear=True,
            ):
                service = create_lookup_service("movie", "tmdb")

            provider = service.provider
            assert isinstance(provider, TmdbProvider)
            self.assertEqual(provider.read_access_token, "direct-token")
            self.assertIsNone(provider.api_key)

        with self.subTest(configured="key"):
            with patch.dict(
                os.environ,
                credential_env(
                    TMDB_READ_ACCESS_TOKEN="",
                    TMDB_READ_ACCESS_TOKEN_FILE=missing,
                    TMDB_API_KEY="direct-key",
                ),
                clear=True,
            ):
                service = create_lookup_service("movie", "tmdb")

            provider = service.provider
            assert isinstance(provider, TmdbProvider)
            self.assertIsNone(provider.read_access_token)
            self.assertEqual(provider.api_key, "direct-key")

    def test_tvdb_pin_is_optional(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            config_directory = Path(directory, "media-tool")
            config_directory.mkdir()
            (config_directory / "tvdb-api-key").write_text(
                "tvdb-key\n", encoding="utf-8"
            )
            with patch.dict(
                os.environ,
                credential_env(XDG_CONFIG_HOME=directory),
                clear=True,
            ):
                service = create_lookup_service("tv", "tvdb")

        provider = service.provider
        assert isinstance(provider, TvdbProvider)
        self.assertEqual(provider.api_key, "tvdb-key")
        self.assertIsNone(provider.pin)

    def test_reports_unreadable_credential_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "not-a-file")
            path.mkdir()
            with patch.dict(
                os.environ,
                credential_env(TMDB_API_KEY_FILE=str(path)),
                clear=True,
            ):
                with self.assertRaisesRegex(MediaLookupError, "TMDB_API_KEY_FILE"):
                    create_lookup_service("movie", "tmdb")

    def test_reports_missing_credential_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "missing-key")
            with patch.dict(
                os.environ,
                credential_env(TVDB_API_KEY_FILE=str(path)),
                clear=True,
            ):
                with self.assertRaisesRegex(MediaLookupError, "TVDB_API_KEY_FILE"):
                    create_lookup_service("tv", "tvdb")

    def test_reports_empty_credential_file(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "empty-key")
            path.write_text(" \n\t", encoding="utf-8")
            with patch.dict(
                os.environ,
                credential_env(TVDB_API_KEY_FILE=str(path)),
                clear=True,
            ):
                with self.assertRaisesRegex(MediaLookupError, "is empty"):
                    create_lookup_service("tv", "tvdb")

    def test_factory_allows_web_only_without_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(
                os.environ,
                credential_env(XDG_CONFIG_HOME=directory),
                clear=True,
            ):
                service = create_lookup_service(
                    "tv",
                    "tvdb",
                    web_fallback=True,
                )
        self.assertIsNone(service.provider)
        self.assertIsNotNone(service.fallback)

    def test_factory_rejects_tvdb_movies(self) -> None:
        with patch.dict(os.environ, credential_env(), clear=True):
            with self.assertRaisesRegex(MediaLookupError, "TV series only"):
                create_lookup_service("movie", "tvdb")

    def test_credential_discovery_ignores_the_ambient_environment(
        self,
    ) -> None:
        """Guard the hermetic-environment contract itself.

        A real ``TMDB_API_KEY`` in the developer's shell (``.envrc``
        sources ``.env``) must not reach the factory, and credential
        discovery must not fall back to the real ``~/.config``.
        """

        with patch.dict(
            os.environ,
            {"TMDB_API_KEY": "leaked-from-the-real-environment"},
            clear=False,
        ):
            with patch.dict(os.environ, credential_env(), clear=True):
                self.assertNotIn("TMDB_API_KEY", os.environ)
                self.assertEqual(
                    os.environ["XDG_CONFIG_HOME"],
                    ISOLATED_CONFIG_HOME,
                )
                with self.assertRaisesRegex(MediaLookupError, "credentials"):
                    create_lookup_service("movie", "tmdb")

    def test_missing_home_reports_missing_credentials(self) -> None:
        """An unresolvable home directory must not crash the lookup.

        ``_default_credential_path`` calls ``Path.home()``, which raises
        ``RuntimeError`` when neither ``HOME`` nor a passwd entry
        resolves -- containers and systemd units using ``ProtectHome``
        hit this. There is simply no default credential location then,
        so the run must report missing credentials rather than traceback.
        """

        with patch.dict(
            os.environ,
            credential_env(HOME=None, XDG_CONFIG_HOME=None),
            clear=True,
        ):
            with patch(
                "media_tool.lookup.Path.home",
                side_effect=RuntimeError("Could not determine home"),
            ):
                with self.assertRaisesRegex(MediaLookupError, "credentials"):
                    create_lookup_service("movie", "tmdb")

    def test_missing_home_still_allows_explicit_credentials(self) -> None:
        """A credential given directly must work with no home at all."""

        with patch.dict(
            os.environ,
            credential_env(
                HOME=None,
                XDG_CONFIG_HOME=None,
                TMDB_API_KEY="direct-key",
            ),
            clear=True,
        ):
            with patch(
                "media_tool.lookup.Path.home",
                side_effect=RuntimeError("Could not determine home"),
            ):
                service = create_lookup_service("movie", "tmdb")

        provider = service.provider
        assert isinstance(provider, TmdbProvider)
        self.assertEqual(provider.api_key, "direct-key")

    def test_missing_home_allows_the_web_fallback(self) -> None:
        with patch.dict(
            os.environ,
            credential_env(HOME=None, XDG_CONFIG_HOME=None),
            clear=True,
        ):
            with patch(
                "media_tool.lookup.Path.home",
                side_effect=RuntimeError("Could not determine home"),
            ):
                service = create_lookup_service(
                    "movie",
                    "tmdb",
                    web_fallback=True,
                )

        self.assertIsNone(service.provider)
        self.assertIsNotNone(service.fallback)

    def test_factory_rejects_missing_credentials_without_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(
                os.environ,
                credential_env(XDG_CONFIG_HOME=directory),
                clear=True,
            ):
                with self.assertRaisesRegex(MediaLookupError, "credentials"):
                    create_lookup_service("movie", "tmdb")


class HttpClientTests(unittest.TestCase):
    class Response(io.BytesIO):
        def __init__(self, payload: bytes, charset: str = "utf-8") -> None:
            super().__init__(payload)
            self.headers = Message()
            self.headers["Content-Type"] = f"text/plain; charset={charset}"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    def test_safe_url_hides_secrets_and_brackets_ipv6(self) -> None:
        self.assertEqual(
            _safe_url(
                "https://user:secret@[2001:db8::1]:8443/path?"
                "token=secret#fragment"
            ),
            "https://[2001:db8::1]:8443/path",
        )

    def test_reads_get_and_post_json(self) -> None:
        responses = [
            self.Response(b'{"ok": true}'),
            self.Response(b'{"posted": true}'),
        ]
        with patch(
            "media_tool.lookup.urllib.request.urlopen",
            side_effect=responses,
        ) as urlopen:
            client = HttpClient()
            self.assertEqual(client.get_json("https://example.test/a"), {"ok": True})
            self.assertEqual(
                client.post_json("https://example.test/b", {"key": "value"}),
                {"posted": True},
            )

        request = urlopen.call_args_list[1].args[0]
        self.assertEqual(request.method, "POST")
        self.assertIn(b'"key": "value"', request.data)

    def test_reports_http_and_transport_errors(self) -> None:
        error = urllib.error.HTTPError(
            "https://example.test/a",
            403,
            "Forbidden",
            Message(),
            None,
        )
        with patch(
            "media_tool.lookup.urllib.request.urlopen",
            side_effect=error,
        ):
            with self.assertRaisesRegex(ProviderRequestError, "HTTP 403") as raised:
                HttpClient().get_text("https://example.test/a?secret=value")
        self.assertEqual(raised.exception.status, 403)
        self.assertNotIn("secret", str(raised.exception))

        with patch(
            "media_tool.lookup.urllib.request.urlopen",
            side_effect=urllib.error.URLError("offline"),
        ):
            with self.assertRaisesRegex(ProviderRequestError, "offline"):
                HttpClient().get_text("https://example.test/a")

    def test_rejects_invalid_json_and_oversized_responses(self) -> None:
        with patch(
            "media_tool.lookup.urllib.request.urlopen",
            return_value=self.Response(b"{broken"),
        ):
            with self.assertRaisesRegex(ProviderRequestError, "invalid JSON"):
                HttpClient().get_json("https://example.test/a")

        with patch(
            "media_tool.lookup.urllib.request.urlopen",
            return_value=self.Response(b"123456"),
        ), patch("media_tool.lookup._MAX_RESPONSE_BYTES", 5):
            with self.assertRaisesRegex(ProviderRequestError, "too large"):
                HttpClient().get_text("https://example.test/a")

    def test_wraps_unknown_response_charset(self) -> None:
        with patch(
            "media_tool.lookup.urllib.request.urlopen",
            return_value=self.Response(b"{}", charset="not-a-charset"),
        ):
            with self.assertRaisesRegex(
                ProviderRequestError,
                "unknown response charset",
            ) as raised:
                HttpClient().get_text(
                    "https://example.test/a?secret=value"
                )

        self.assertNotIn("secret", str(raised.exception))


class EpisodeTableRowTests(unittest.TestCase):
    """Cover the web-fallback episode table heuristic.

    The scraped-page path reads season and episode out of a table when
    no SxxEyy code is present in a cell. Nothing tested it directly.
    """

    ROWS = (
        ("Season", "Episode", "Title", "Aired"),
        ("1", "1", "Pilot", "2020-01-01"),
        ("1", "2", "Second One", "2020-01-08"),
        ("2", "2", "Mirror Match", "2021-01-08"),
        ("2", "3", "Third", "2021-01-15"),
        ("10", "10", "Double Digits", "2029-01-01"),
    )

    def lookup(
        self,
        season: int,
        episode: int,
        rows: tuple[tuple[str, ...], ...] | None = None,
    ) -> str | None:
        query = LookupQuery(
            media_type="tv",
            title="Show",
            year=None,
            season=season,
            episode=episode,
        )
        found = _episode_from_table_rows(rows or self.ROWS, query)
        return None if found is None else found.get("name")

    def test_resolves_when_season_differs_from_episode(self) -> None:
        self.assertEqual(self.lookup(1, 2), "Second One")
        self.assertEqual(self.lookup(2, 3), "Third")

    def test_resolves_when_season_equals_episode(self) -> None:
        """Both cells holding the same number must still match.

        Assigning each numeric cell independently matched the season
        twice and left the episode unset, so S01E01 -- the most common
        episode of all -- never resolved through this path.
        """

        self.assertEqual(self.lookup(1, 1), "Pilot")
        self.assertEqual(self.lookup(2, 2), "Mirror Match")
        self.assertEqual(self.lookup(10, 10), "Double Digits")

    def test_accepts_either_column_order(self) -> None:
        reversed_rows = (
            ("Episode", "Season", "Title"),
            ("2", "1", "Rev Two"),
            ("1", "1", "Rev One"),
        )

        self.assertEqual(self.lookup(1, 2, reversed_rows), "Rev Two")
        self.assertEqual(self.lookup(1, 1, reversed_rows), "Rev One")

    def test_returns_none_when_no_row_matches(self) -> None:
        self.assertIsNone(self.lookup(5, 9))
        self.assertIsNone(self.lookup(1, 99))

    def test_an_explicit_episode_code_takes_precedence(self) -> None:
        rows = (("S02E05", "Coded Title", "2021-02-01"),)

        self.assertEqual(self.lookup(2, 5, rows), "Coded Title")
        self.assertIsNone(self.lookup(2, 6, rows))


class TvdbIdentifierTests(unittest.TestCase):
    """Cover identifier extraction from a TVDB search result."""

    def test_accepts_bare_and_typed_identifiers(self) -> None:
        cases = {
            "73244": {"tvdb_id": "73244"},
            "1234": {"id": "movie-1234"},
            "99": {"id": "episode-99"},
            "42": {"tvdb_id": " 42 "},
        }
        for expected, item in cases.items():
            with self.subTest(item=item):
                self.assertEqual(_tvdb_identifier(item), expected)

    def test_accepts_an_integer_identifier(self) -> None:
        self.assertEqual(_tvdb_identifier({"id": 73244}), "73244")

    def test_rejects_a_title_slug_ending_in_digits(self) -> None:
        """A trailing number must not be mistaken for the series id.

        Matching any trailing digits turned a slug whose title ends in a
        year into that year, which then fetched an unrelated series.
        """

        for value in (
            "example-show-2019",
            "an-example-title-2005",
            "a-b-c-1234",
        ):
            with self.subTest(value=value):
                self.assertIsNone(_tvdb_identifier({"id": value}))

    def test_rejects_identifiers_without_any_digits(self) -> None:
        for value in ("example-show", "", "   "):
            with self.subTest(value=value):
                self.assertIsNone(_tvdb_identifier({"id": value}))

    def test_prefers_tvdb_id_over_id(self) -> None:
        item = {"tvdb_id": "111", "id": "series-222"}

        self.assertEqual(_tvdb_identifier(item), "111")

    def test_falls_back_to_id_when_tvdb_id_is_absent(self) -> None:
        self.assertEqual(
            _tvdb_identifier({"tvdb_id": None, "id": "series-222"}),
            "222",
        )


class HttpTransportProtocolTests(unittest.TestCase):
    """The injected transport is a protocol, not the concrete client.

    Every provider takes its transport by injection and the tests supply
    an in-memory double. Naming HttpClient in those signatures made the
    double a type error at each call site while working perfectly at
    runtime, which is the wrong way round.
    """

    def test_the_concrete_client_satisfies_it(self) -> None:
        for name in ("get_text", "get_json", "post_json"):
            with self.subTest(method=name):
                self.assertEqual(
                    inspect.signature(getattr(HttpClient, name)),
                    inspect.signature(getattr(HttpTransport, name)),
                )

    def test_the_test_double_satisfies_it(self) -> None:
        for name in ("get_text", "get_json", "post_json"):
            with self.subTest(method=name):
                self.assertTrue(callable(getattr(FakeHttp(), name)))

    def test_an_unrelated_transport_is_accepted(self) -> None:
        """Anything with the three methods works, with no subclassing."""

        class Recording:
            def __init__(self) -> None:
                self.urls: list[str] = []

            def get_text(self, url, *, headers=None):
                self.urls.append(url)
                return "{}"

            def get_json(self, url, *, headers=None):
                self.urls.append(url)
                return {"results": []}

            def post_json(self, url, payload, *, headers=None):
                self.urls.append(url)
                return {}

        transport = Recording()
        provider = TmdbProvider(api_key="key", http=transport)
        query = LookupQuery(media_type="movie", title="Example", year=None)

        self.assertEqual(provider.search(query), ())
        self.assertEqual(
            [url.split("?", 1)[0] for url in transport.urls],
            ["https://api.themoviedb.org/3/search/movie"],
        )

    def test_the_protocol_is_exported(self) -> None:
        import media_tool

        self.assertIn("HttpTransport", media_tool.__all__)
        self.assertIs(media_tool.HttpTransport, HttpTransport)


if __name__ == "__main__":
    unittest.main()
