# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Optional TMDB/TVDB title metadata lookup with explicit web fallback."""

from __future__ import annotations

import difflib
import json
import os
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal, Protocol

from .naming import SourceSkipped, TitleMetadata

MediaType = Literal["movie", "tv"]
ProviderName = Literal["tmdb", "tvdb"]

_TMDB_BASE = "https://api.themoviedb.org"
_TVDB_BASE = "https://api4.thetvdb.com/v4"
_TMDB_WEB = "https://www.themoviedb.org"
_TVDB_WEB = "https://thetvdb.com"
_USER_AGENT = "media-tool/0.1 (+https://github.com/sudorook/media-tool)"
_HTTP_TIMEOUT_SECONDS = 15
_MAX_RESPONSE_BYTES = 5 * 1024 * 1024
_TVDB_NON_CONTENT_SLUGS = frozenset({"create"})
_TVDB_MAX_PAGES = 100
_TVDB_EPISODE_PAGE_SIZE = 500
# A TVDB typed reference, such as "series-73244". One alphabetic segment
# only, so a multi-word title slug ending in digits does not match.
_TVDB_TYPED_IDENTIFIER_RE = re.compile(
    r"[A-Za-z]+-(?P<identifier>\d+)"
)
_EPISODE_RE = re.compile(
    r"(?P<title>.+?)(?: \((?P<year>\d{4})\))? "
    r"(?P<code>S(?P<season>\d{2,})E(?P<episode>\d{2,}))"
    r"(?: (?:- )?(?P<episode_title>.+))?",
    re.IGNORECASE,
)
_DATED_EPISODE_FIRST_RE = re.compile(
    r"^S(?P<season>\d+)\s+E(?P<episode>\d+)"
    r"\s*[：:]\s*(?P<episode_title>.+?)"
    r"\s*[：:]\s*"
    r"(?P<date>\d{1,4}\s*[/⧸⁄-]\s*\d{1,2}\s*[/⧸⁄-]\s*\d{1,4})"
    r"\s*[：:]\s*(?P<title>.+?)"
    r"(?:\s+\[[^\]]*\])?\s*$",
    re.IGNORECASE,
)
_MOVIE_YEAR_RE = re.compile(r"(?P<title>.+) \((?P<year>\d{4})\)")
_TRAILING_YEAR_RE = re.compile(r"^(?P<title>.+?)(?: \((?P<year>\d{4})\))?$")
_JSON_LD_COMMENT_CDATA_RE = re.compile(
    r"\s*/\*\s*<!\[CDATA\[\s*\*/(?P<body>.*?)/\*\s*\]\]>\s*\*/\s*",
    re.DOTALL,
)
_JSON_LD_CDATA_RE = re.compile(
    r"\s*<!\[CDATA\[(?P<body>.*?)\]\]>\s*",
    re.DOTALL,
)
_JSON_LD_HTML_COMMENT_RE = re.compile(
    r"\s*<!--(?P<body>.*?)-->\s*",
    re.DOTALL,
)


class MediaLookupError(ValueError):
    """Raised when requested provider metadata cannot be obtained safely."""


class LookupCancelled(MediaLookupError):
    """Raised when an ambiguous match is not selected."""


class ProviderRequestError(MediaLookupError):
    """Raised for HTTP, transport, or response-decoding failures."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class EpisodeNotMatched(MediaLookupError, SourceSkipped):
    """Raised when a title without SxxEyy matches no episode confidently.

    A ``SourceSkipped`` as well, so a rename plan leaves that one file
    alone and keeps the rest; a ``MediaLookupError`` for callers that
    resolve a single title.
    """


@dataclass(frozen=True)
class LookupQuery:
    """Structured metadata lookup request parsed from a cleaned filename."""

    media_type: MediaType
    title: str
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    episode_title: str | None = None

    def cache_key(self, provider: str) -> str:
        return json.dumps(
            [
                provider,
                self.media_type,
                self.title.casefold(),
                self.year,
                self.season,
                self.episode,
            ],
            separators=(",", ":"),
        )


@dataclass(frozen=True)
class ProviderMatch:
    """A provider search result before details are resolved."""

    provider: str
    identifier: str
    title: str
    year: int | None = None
    release_date: str | None = None
    overview: str | None = None
    url_path: str | None = field(default=None, compare=False)


@dataclass(frozen=True)
class LookupResult:
    """Normalized provider metadata used to replace an offline title."""

    provider: str
    identifier: str
    media_type: MediaType
    title: str
    year: int | None = None
    season: int | None = None
    episode: int | None = None
    episode_title: str | None = None

    @property
    def display_title(self) -> str:
        title = self.title.strip()
        if self.year is not None:
            title = f"{title} ({self.year})"
        if self.media_type == "movie":
            return title
        if self.season is None or self.episode is None:
            raise MediaLookupError("TV lookup result has no season or episode")
        title = f"{title} S{self.season:02d}E{self.episode:02d}"
        if self.episode_title:
            title = f"{title} - {self.episode_title.strip()}"
        return title


Selector = Callable[[tuple[ProviderMatch, ...]], ProviderMatch]
# Given the cleaned title and the candidate episodes, return the chosen
# one, or None to leave the file as it is.
EpisodeSelector = Callable[
    [str, tuple[LookupResult, ...]],
    LookupResult | None,
]


class Provider:
    """Interface shared by API and best-effort web metadata providers."""

    name: str

    def search(self, query: LookupQuery) -> tuple[ProviderMatch, ...]:
        raise NotImplementedError

    def details(
        self,
        match: ProviderMatch,
        query: LookupQuery,
    ) -> LookupResult:
        raise NotImplementedError

    def episodes(self, match: ProviderMatch) -> tuple[LookupResult, ...]:
        """Return every numbered episode of the series, all seasons."""

        raise MediaLookupError(
            f"{self.name} cannot list a series' episodes"
        )


def _safe_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        port = None
    netloc = f"{host}:{port}" if port is not None else host
    return urllib.parse.urlunsplit(
        (parts.scheme, netloc, parts.path, "", "")
    )


class HttpTransport(Protocol):
    """The HTTP surface the providers depend on.

    Declared as a protocol because every provider takes its transport by
    injection, and the tests supply an in-memory double rather than a
    subclass. Naming the concrete ``HttpClient`` in those signatures
    made the double a type error at every call site while working
    perfectly at runtime.
    """

    def get_text(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> str:
        """Fetch ``url`` and return the decoded body."""
        ...

    def get_json(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        """Fetch ``url`` and parse the body as JSON."""
        ...

    def post_json(
        self,
        url: str,
        payload: Mapping[str, object],
        *,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        """POST ``payload`` as JSON and parse the response."""
        ...


class HttpClient:
    """Small standard-library JSON/text HTTP client."""

    def __init__(self, *, timeout: int = _HTTP_TIMEOUT_SECONDS) -> None:
        self.timeout = timeout

    def get_text(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> str:
        request = urllib.request.Request(
            url,
            headers={"User-Agent": _USER_AGENT, **dict(headers or {})},
        )
        return self._read(request, url)

    def get_json(
        self,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        return self._decode_json(self.get_text(url, headers=headers), url)

    def post_json(
        self,
        url: str,
        payload: Mapping[str, object],
        *,
        headers: Mapping[str, str] | None = None,
    ) -> Any:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "User-Agent": _USER_AGENT,
                "Content-Type": "application/json",
                "Accept": "application/json",
                **dict(headers or {}),
            },
            method="POST",
        )
        return self._decode_json(self._read(request, url), url)

    def _read(
        self,
        request: urllib.request.Request,
        url: str,
    ) -> str:
        try:
            with urllib.request.urlopen(
                request,
                timeout=self.timeout,
            ) as response:
                data = response.read(_MAX_RESPONSE_BYTES + 1)
                charset = response.headers.get_content_charset() or "utf-8"
        except urllib.error.HTTPError as error:
            raise ProviderRequestError(
                f"HTTP {error.code} from {_safe_url(url)}",
                status=error.code,
            ) from error
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise ProviderRequestError(
                f"cannot reach {_safe_url(url)}: {error}"
            ) from error
        if len(data) > _MAX_RESPONSE_BYTES:
            raise ProviderRequestError(
                f"response from {_safe_url(url)} is too large"
            )
        try:
            return data.decode(charset, errors="replace")
        # The builtin LookupError: decode raises it for a codec name it
        # does not know. Spelling it plainly only became possible once
        # this module stopped shadowing it.
        except LookupError as error:
            raise ProviderRequestError(
                f"unknown response charset from {_safe_url(url)}"
            ) from error

    @staticmethod
    def _decode_json(text: str, url: str) -> Any:
        try:
            return json.loads(text)
        except json.JSONDecodeError as error:
            raise ProviderRequestError(
                f"invalid JSON from {_safe_url(url)}"
            ) from error


def _require_object(value: object, context: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise ProviderRequestError(f"{context} is not a JSON object")
    return value


def _require_list(value: object, context: str) -> list[Any]:
    if not isinstance(value, list):
        raise ProviderRequestError(f"{context} is not a JSON list")
    return value


def _optional_str(value: object, context: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ProviderRequestError(f"{context} is not a string")
    value = value.strip()
    return value or None


def _required_str(value: object, context: str) -> str:
    result = _optional_str(value, context)
    if result is None:
        raise ProviderRequestError(f"{context} is empty")
    return result


def _optional_int(value: object, context: str) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ProviderRequestError(f"{context} is not an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdecimal():
        return int(value)
    raise ProviderRequestError(f"{context} is not an integer")


def _year(value: object, context: str) -> int | None:
    if isinstance(value, str):
        match = re.match(r"^\s*(\d{4})", value)
        if match is not None:
            return int(match.group(1))
        if not value.strip():
            return None
    result = _optional_int(value, context)
    if result is not None and not 1000 <= result <= 9999:
        raise ProviderRequestError(f"{context} is out of range")
    return result


def _provider_title(value: object, context: str) -> str:
    title = _required_str(value, context)
    if "\x00" in title:
        raise ProviderRequestError(f"{context} contains NUL")
    return title


def _optional_provider_title(value: object, context: str) -> str | None:
    title = _optional_str(value, context)
    if title is None:
        return None
    if "\x00" in title:
        raise ProviderRequestError(f"{context} contains NUL")
    return title


def _normalized_title(value: str) -> str:
    return " ".join(value.casefold().split())


def _validate_query(
    query: LookupQuery,
    *,
    require_episode: bool = True,
) -> None:
    if query.media_type not in {"movie", "tv"}:
        raise MediaLookupError(f"unsupported media type {query.media_type!r}")
    if not query.title.strip():
        raise MediaLookupError("lookup title is empty")
    if query.year is not None and not 1000 <= query.year <= 9999:
        raise MediaLookupError("lookup year is out of range")
    if query.media_type == "movie":
        if query.season is not None or query.episode is not None:
            raise MediaLookupError(
                "movie lookup cannot include a season or episode"
            )
        return
    if query.season is not None and query.season < 0:
        raise MediaLookupError("TV season must be non-negative")
    if query.episode is not None and query.episode < 0:
        raise MediaLookupError("TV episode must be non-negative")
    if require_episode and (
        query.season is None or query.episode is None
    ):
        raise MediaLookupError("TV lookup requires a season and episode")
    if query.episode_title is not None and "\x00" in query.episode_title:
        raise MediaLookupError("episode title contains NUL")


def parse_cleaned_title(title: str, media_type: MediaType) -> LookupQuery:
    """Parse the offline-cleaned title into a provider query."""

    cleaned = " ".join(title.split())
    if not cleaned:
        raise MediaLookupError("lookup title is empty")
    if media_type == "movie":
        match = _MOVIE_YEAR_RE.fullmatch(cleaned)
        if match is not None:
            return LookupQuery(
                media_type="movie",
                title=match.group("title").strip(),
                year=int(match.group("year")),
            )
        return LookupQuery(media_type="movie", title=cleaned)

    match = _EPISODE_RE.fullmatch(cleaned)
    if match is None:
        dated = _DATED_EPISODE_FIRST_RE.fullmatch(cleaned)
        if dated is None:
            raise MediaLookupError(
                f"{cleaned!r} has no supported SxxEyy episode identifier"
            )
        return LookupQuery(
            media_type="tv",
            title=dated.group("title").strip(),
            season=int(dated.group("season")),
            episode=int(dated.group("episode")),
            episode_title=dated.group("episode_title").strip(),
        )
    season = int(match.group("season"))
    episode = int(match.group("episode"))
    year_text = match.group("year")
    episode_title = match.group("episode_title")
    return LookupQuery(
        media_type="tv",
        title=match.group("title").strip(),
        year=int(year_text) if year_text else None,
        season=season,
        episode=episode,
        episode_title=episode_title.strip() if episode_title else None,
    )


def _numeric_identifier(value: str, context: str) -> str:
    identifier = value.strip()
    if not identifier.isdecimal() or int(identifier) <= 0:
        raise ProviderRequestError(f"{context} is invalid")
    return str(int(identifier))


def _tmdb_web_path(
    match: ProviderMatch,
    media_type: str,
) -> str:
    if match.url_path is not None:
        pattern = re.compile(
            rf"/{media_type}/\d+(?:-[^/?#]+)?"
        )
        if pattern.fullmatch(match.url_path) is not None:
            return match.url_path
    identifier = _numeric_identifier(match.identifier, "TMDB identifier")
    return f"/{media_type}/{identifier}"


class TmdbProvider(Provider):
    """TMDB v3 API adapter for movies and TV series."""

    name = "tmdb"

    def __init__(
        self,
        *,
        read_access_token: str | None = None,
        api_key: str | None = None,
        http: HttpTransport | None = None,
    ) -> None:
        self.read_access_token = read_access_token
        self.api_key = api_key
        self.http = http or HttpClient()
        self._movie_details: dict[str, Mapping[str, Any]] = {}
        self._series_details: dict[str, Mapping[str, Any]] = {}
        self._season_episodes: dict[
            tuple[str, int],
            tuple[Mapping[str, Any], ...],
        ] = {}

    @property
    def configured(self) -> bool:
        return bool(self.read_access_token or self.api_key)

    def _json(
        self,
        path: str,
        parameters: Mapping[str, object] | None = None,
    ) -> Any:
        query = dict(parameters or {})
        query.setdefault("language", "en-US")
        headers: dict[str, str] = {"Accept": "application/json"}
        if self.read_access_token:
            headers["Authorization"] = f"Bearer {self.read_access_token}"
        elif self.api_key:
            query["api_key"] = self.api_key
        else:
            raise MediaLookupError("TMDB credentials are not configured")
        url = f"{_TMDB_BASE}{path}?{urllib.parse.urlencode(query)}"
        return self.http.get_json(url, headers=headers)

    def search(self, query: LookupQuery) -> tuple[ProviderMatch, ...]:
        _validate_query(query, require_episode=False)
        if query.media_type == "movie":
            path = "/3/search/movie"
            parameters: dict[str, object] = {
                "query": query.title,
                "include_adult": "false",
            }
            year_parameter = "year"
            title_field = "title"
            date_field = "release_date"
        else:
            path = "/3/search/tv"
            parameters = {"query": query.title, "include_adult": "false"}
            year_parameter = "first_air_date_year"
            title_field = "name"
            date_field = "first_air_date"
        if query.year is not None:
            parameters[year_parameter] = query.year

        def search_matches(
            search_parameters: Mapping[str, object],
        ) -> tuple[ProviderMatch, ...]:
            payload = self._json(path, search_parameters)
            results = _require_list(
                _require_object(payload, "TMDB search response").get("results"),
                "TMDB search results",
            )
            matches: list[ProviderMatch] = []
            for raw in results:
                item = _require_object(raw, "TMDB search result")
                identifier = _optional_int(item.get("id"), "TMDB result id")
                if identifier is None:
                    continue
                matches.append(
                    ProviderMatch(
                        provider=self.name,
                        identifier=str(identifier),
                        title=_provider_title(
                            item.get(title_field),
                            "TMDB result title",
                        ),
                        year=_year(item.get(date_field), "TMDB result year"),
                        release_date=_optional_provider_title(
                            item.get(date_field),
                            "TMDB result release date",
                        ),
                        overview=_optional_provider_title(
                            item.get("overview"),
                            "TMDB result overview",
                        ),
                    )
                )
            return tuple(matches)

        matches = search_matches(parameters)
        wanted = _normalized_title(query.title)
        if query.year is not None and not any(
            _normalized_title(match.title) == wanted for match in matches
        ):
            parameters.pop(year_parameter, None)
            matches = search_matches(parameters)
        return matches

    def details(
        self,
        match: ProviderMatch,
        query: LookupQuery,
    ) -> LookupResult:
        _validate_query(query)
        identifier = _numeric_identifier(
            match.identifier,
            "TMDB identifier",
        )
        if query.media_type == "movie":
            payload = self._movie_details.get(identifier)
            if payload is None:
                payload = _require_object(
                    self._json(f"/3/movie/{identifier}"),
                    "TMDB movie response",
                )
                self._movie_details[identifier] = payload
            return LookupResult(
                provider=self.name,
                identifier=identifier,
                media_type="movie",
                title=_provider_title(payload.get("title"), "TMDB title"),
                year=_year(payload.get("release_date"), "TMDB year"),
            )

        series = self._series_details.get(identifier)
        if series is None:
            series = _require_object(
                self._json(f"/3/tv/{identifier}"),
                "TMDB series response",
            )
            self._series_details[identifier] = series
        season_key = (identifier, query.season or 0)
        episodes = self._season_episodes.get(season_key)
        if episodes is None:
            season = _require_object(
                self._json(
                    f"/3/tv/{identifier}/season/{query.season}"
                ),
                "TMDB season response",
            )
            episodes = tuple(
                _require_object(raw, "TMDB episode")
                for raw in _require_list(
                    season.get("episodes"),
                    "TMDB season episodes",
                )
            )
            self._season_episodes[season_key] = episodes
        for episode in episodes:
            number = _optional_int(
                episode.get("episode_number"),
                "TMDB episode number",
            )
            if number != query.episode:
                continue
            return LookupResult(
                provider=self.name,
                identifier=identifier,
                media_type="tv",
                title=_provider_title(series.get("name"), "TMDB series title"),
                year=_year(
                    series.get("first_air_date"),
                    "TMDB series year",
                ),
                season=query.season,
                episode=query.episode,
                episode_title=_optional_provider_title(
                    episode.get("name"),
                    "TMDB episode title",
                ),
            )
        raise MediaLookupError(
            f"TMDB has no episode {query.season}x{query.episode}"
        )


class TvdbProvider(Provider):
    """TVDB v4 API adapter for TV series only."""

    name = "tvdb"

    def __init__(
        self,
        *,
        api_key: str,
        pin: str | None = None,
        language: str | None = "eng",
        http: HttpTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.pin = pin
        normalized_language = (
            language.strip().lower() if language is not None else ""
        )
        self.language = normalized_language or None
        self.http = http or HttpClient()
        self._token: str | None = None
        self._series_details: dict[str, Mapping[str, Any]] = {}
        self._series_titles: dict[str, str | None] = {}
        # Keyed by season, or None for every season at once.
        self._season_episodes: dict[
            tuple[str, int | None],
            tuple[Mapping[str, Any], ...],
        ] = {}

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _login(self) -> str:
        payload: dict[str, object] = {"apikey": self.api_key}
        if self.pin:
            payload["pin"] = self.pin
        response = _require_object(
            self.http.post_json(f"{_TVDB_BASE}/login", payload),
            "TVDB login response",
        )
        data = _require_object(
            response.get("data"),
            "TVDB login data",
        )
        token = _required_str(data.get("token"), "TVDB token")
        self._token = token
        return token

    def _json(
        self,
        path: str,
        parameters: Mapping[str, object] | None = None,
    ) -> Any:
        token = self._token or self._login()
        if path.startswith(("http://", "https://")):
            url = path
        else:
            url = f"{_TVDB_BASE}{path}"
        if parameters:
            url = f"{url}?{urllib.parse.urlencode(parameters)}"
        headers = {
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
        }
        try:
            return self.http.get_json(url, headers=headers)
        except ProviderRequestError as error:
            if error.status != 401:
                raise
        self._token = None
        token = self._login()
        headers["Authorization"] = f"Bearer {token}"
        return self.http.get_json(url, headers=headers)

    def search(self, query: LookupQuery) -> tuple[ProviderMatch, ...]:
        _validate_query(query, require_episode=False)
        if query.media_type != "tv":
            raise MediaLookupError("TVDB lookup supports TV series only")
        parameters: dict[str, object] = {
            "query": query.title,
            "type": "series",
            "limit": 20,
        }
        if query.year is not None:
            parameters["year"] = query.year
        payload = _require_object(
            self._json("/search", parameters),
            "TVDB search response",
        )
        results = _require_list(
            payload.get("data"),
            "TVDB search results",
        )
        matches: list[ProviderMatch] = []
        for raw in results:
            item = _require_object(raw, "TVDB search result")
            identifier = _tvdb_identifier(item)
            if identifier is None:
                continue
            matches.append(
                ProviderMatch(
                    provider=self.name,
                    identifier=identifier,
                    title=_provider_title(
                        item.get("name") or item.get("title"),
                        "TVDB result title",
                    ),
                    year=_year(item.get("year"), "TVDB result year"),
                )
            )
        return tuple(matches)

    def _series_title(
        self,
        identifier: str,
        series_data: Mapping[str, Any],
    ) -> str:
        original_title = _provider_title(
            series_data.get("name"),
            "TVDB series title",
        )
        if self.language is None:
            return original_title
        if identifier not in self._series_titles:
            translated_title: str | None
            try:
                payload = _require_object(
                    self._json(
                        f"/series/{identifier}/translations/{self.language}"
                    ),
                    "TVDB series translation response",
                )
            except ProviderRequestError as error:
                if error.status != 404:
                    raise
                translated_title = None
            else:
                translation = _require_object(
                    payload.get("data"),
                    "TVDB series translation data",
                )
                translated_title = _optional_provider_title(
                    translation.get("name"),
                    "TVDB translated series title",
                )
            self._series_titles[identifier] = translated_title
        return self._series_titles[identifier] or original_title

    def _fetch_season_episodes(
        self,
        identifier: str,
        season: int | None,
        language: str | None,
    ) -> tuple[Mapping[str, Any], ...]:
        """Fetch one season's episodes, or every season's for ``None``."""

        suffix = f"/{language}" if language is not None else ""
        expected_page_path = (
            f"/series/{identifier}/episodes/default{suffix}"
        )
        expected_page_url_path = f"/v4{expected_page_path}"
        collected: list[Mapping[str, Any]] = []
        next_url: str | None = None
        followed: set[str] = set()
        page_number = 0
        manual_pages = 0
        while True:
            if next_url is None:
                if manual_pages >= _TVDB_MAX_PAGES:
                    raise ProviderRequestError(
                        "TVDB episode pagination has too many pages"
                    )
                parameters: dict[str, object] = {"page": page_number}
                if season is not None:
                    parameters["season"] = season
                payload = self._json(expected_page_path, parameters)
                manual_pages += 1
            else:
                if len(followed) >= _TVDB_MAX_PAGES:
                    raise ProviderRequestError(
                        "TVDB episode pagination has too many pages"
                    )
                if next_url in followed:
                    raise ProviderRequestError(
                        "TVDB episode pagination repeats a page"
                    )
                followed.add(next_url)
                page_parameters = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(next_url).query
                ).get("page")
                if (
                    page_parameters
                    and page_parameters[-1].strip().isdecimal()
                ):
                    page_number = int(page_parameters[-1])
                else:
                    page_number += 1
                payload = self._json(next_url)
            response = _require_object(
                payload,
                "TVDB episode response",
            )
            episode_data = _require_object(
                response.get("data"),
                "TVDB episode data",
            )
            page_episodes = tuple(
                _require_object(raw, "TVDB episode")
                for raw in _require_list(
                    episode_data.get("episodes"),
                    "TVDB episodes",
                )
            )
            for episode in page_episodes:
                if language is not None and season is not None:
                    season_number = _optional_int(
                        episode.get("seasonNumber"),
                        "TVDB season number",
                    )
                    if (
                        season_number is not None
                        and season_number != season
                    ):
                        continue
                collected.append(episode)
            links_value = episode_data.get("links")
            if links_value is None:
                if (
                    language is not None
                    and len(page_episodes) == _TVDB_EPISODE_PAGE_SIZE
                ):
                    page_number += 1
                    continue
                break
            links = _require_object(
                links_value,
                "TVDB episode links",
            )
            next_url = _tvdb_next_page(
                links.get("next"),
                expected_path=expected_page_url_path,
            )
            if next_url is None:
                break
        return tuple(collected)

    def details(
        self,
        match: ProviderMatch,
        query: LookupQuery,
    ) -> LookupResult:
        _validate_query(query)
        if query.media_type != "tv":
            raise MediaLookupError("TVDB lookup supports TV series only")
        identifier = _numeric_identifier(
            match.identifier,
            "TVDB identifier",
        )
        series_data = self._series_data(identifier)
        assert query.season is not None
        episodes = self._episodes(identifier, query.season)

        for episode in episodes:
            number = _optional_int(
                episode.get("number"),
                "TVDB episode number",
            )
            season_number = _optional_int(
                episode.get("seasonNumber"),
                "TVDB season number",
            )
            if number != query.episode or (
                season_number is not None and season_number != query.season
            ):
                continue
            return LookupResult(
                provider=self.name,
                identifier=match.identifier,
                media_type="tv",
                title=self._series_title(identifier, series_data),
                year=_year(series_data.get("year"), "TVDB series year"),
                season=query.season,
                episode=query.episode,
                episode_title=_optional_provider_title(
                    episode.get("name"),
                    "TVDB episode title",
                ),
            )
        raise MediaLookupError(
            f"TVDB has no episode {query.season}x{query.episode}"
        )

    def episodes(self, match: ProviderMatch) -> tuple[LookupResult, ...]:
        identifier = _numeric_identifier(
            match.identifier,
            "TVDB identifier",
        )
        series_data = self._series_data(identifier)
        title = self._series_title(identifier, series_data)
        year = _year(series_data.get("year"), "TVDB series year")
        results: list[LookupResult] = []
        for episode in self._episodes(identifier, None):
            season = _optional_int(
                episode.get("seasonNumber"),
                "TVDB season number",
            )
            number = _optional_int(
                episode.get("number"),
                "TVDB episode number",
            )
            if season is None or number is None or season < 0 or number < 0:
                continue
            results.append(
                LookupResult(
                    provider=self.name,
                    identifier=match.identifier,
                    media_type="tv",
                    title=title,
                    year=year,
                    season=season,
                    episode=number,
                    episode_title=_optional_provider_title(
                        episode.get("name"),
                        "TVDB episode title",
                    ),
                )
            )
        return tuple(results)

    def _series_data(self, identifier: str) -> Mapping[str, Any]:
        series_data = self._series_details.get(identifier)
        if series_data is None:
            series = _require_object(
                self._json(
                    f"/series/{identifier}/extended",
                    {"short": "true"},
                ),
                "TVDB series response",
            )
            series_data = _require_object(
                series.get("data"),
                "TVDB series data",
            )
            self._series_details[identifier] = series_data
        return series_data

    def _episodes(
        self,
        identifier: str,
        season: int | None,
    ) -> tuple[Mapping[str, Any], ...]:
        """Return cached episodes, preferring the configured language.

        A series with no translation in that language answers 404 or
        with an empty list, so either falls back to the untranslated
        list rather than reporting no episodes at all.
        """

        season_key = (identifier, season)
        episodes = self._season_episodes.get(season_key)
        if episodes is not None:
            return episodes
        if self.language is None:
            episodes = self._fetch_season_episodes(identifier, season, None)
        else:
            try:
                episodes = self._fetch_season_episodes(
                    identifier,
                    season,
                    self.language,
                )
            except ProviderRequestError as error:
                if error.status != 404:
                    raise
                episodes = self._fetch_season_episodes(
                    identifier,
                    season,
                    None,
                )
            else:
                if not episodes:
                    episodes = self._fetch_season_episodes(
                        identifier,
                        season,
                        None,
                    )
        self._season_episodes[season_key] = episodes
        return episodes


def _tvdb_next_page(
    value: object,
    *,
    expected_path: str | None = None,
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ProviderRequestError("TVDB next page link is invalid")
    link = value.strip()
    target = urllib.parse.urlsplit(link)
    base = urllib.parse.urlsplit(_TVDB_BASE)
    if target.scheme != base.scheme or target.netloc != base.netloc:
        raise ProviderRequestError(
            "TVDB next page link has an unexpected origin"
        )
    if target.fragment or (
        expected_path is not None
        and target.path.rstrip("/") != expected_path.rstrip("/")
    ):
        raise ProviderRequestError(
            "TVDB next page link has an unexpected path"
        )
    return link


def _tvdb_identifier(item: Mapping[str, Any]) -> str | None:
    for key in ("tvdb_id", "id"):
        value = item.get(key)
        if value is None:
            continue
        text = str(value).strip()
        if text.isdecimal():
            return text
        # TVDB returns typed references such as "series-73244". Accept
        # those, but not a trailing number anywhere in the string: a
        # title slug ending in a year would otherwise yield that year as
        # the series id and fetch an unrelated show.
        match = _TVDB_TYPED_IDENTIFIER_RE.fullmatch(text)
        if match is not None:
            return match.group("identifier")
    return None


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.link_years: dict[int, int] = {}
        self.json_scripts: list[str] = []
        self.table_rows: list[list[str]] = []
        self._href: str | None = None
        self._text: list[str] = []
        self._last_link_index: int | None = None
        self._script_type: str | None = None
        self._script: list[str] = []
        self._release_date_tag: str | None = None
        self._release_date_text: list[str] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        attributes = dict(attrs)
        lowered = tag.casefold()
        if lowered == "a":
            self._href = attributes.get("href")
            self._text = []
        elif lowered == "script":
            script_type = (attributes.get("type") or "").casefold()
            if "ld+json" in script_type:
                self._script_type = script_type
                self._script = []
        elif lowered == "tr":
            self._row = []
        elif lowered in {"td", "th"} and self._row is not None:
            self._cell = []
        if "release_date" in (attributes.get("class") or "").split():
            self._release_date_tag = lowered
            self._release_date_text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)
        if self._script_type is not None:
            self._script.append(data)
        if self._release_date_tag is not None:
            self._release_date_text.append(data)
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        lowered = tag.casefold()
        if lowered == "a" and self._href is not None:
            text = " ".join("".join(self._text).split())
            if text:
                self.links.append((self._href, text))
                self._last_link_index = len(self.links) - 1
            self._href = None
            self._text = []
        elif lowered == "script" and self._script_type is not None:
            self.json_scripts.append("".join(self._script))
            self._script_type = None
            self._script = []
        elif lowered in {"td", "th"} and self._cell is not None:
            if self._row is not None:
                self._row.append(
                    " ".join("".join(self._cell).split())
                )
            self._cell = None
        elif lowered == "tr" and self._row is not None:
            if any(cell for cell in self._row):
                self.table_rows.append(self._row)
            self._row = None
        if (
            self._release_date_tag is not None
            and lowered == self._release_date_tag
        ):
            text = " ".join("".join(self._release_date_text).split())
            match = re.search(r"\b(?:19|20)\d{2}\b", text)
            if match is not None and self._last_link_index is not None:
                self.link_years[self._last_link_index] = int(match.group())
            self._release_date_tag = None
            self._release_date_text = []


def _parse_page(url: str, html: str) -> _PageParser:
    parser = _PageParser()
    try:
        parser.feed(html)
        parser.close()
    except Exception as error:
        raise MediaLookupError(f"cannot parse public page {_safe_url(url)}") from error
    return parser


def _strip_json_ld_wrapper(value: str) -> str:
    text = value.strip()
    for pattern in (
        _JSON_LD_COMMENT_CDATA_RE,
        _JSON_LD_CDATA_RE,
        _JSON_LD_HTML_COMMENT_RE,
    ):
        match = pattern.fullmatch(text)
        if match is not None:
            return match.group("body").strip()
    return text


def _page_data(
    url: str,
    html: str,
) -> tuple[
    list[tuple[str, str]],
    list[Any],
    list[list[str]],
    dict[int, int],
]:
    parser = _parse_page(url, html)
    objects: list[Any] = []
    for script in parser.json_scripts:
        try:
            payload = json.loads(_strip_json_ld_wrapper(script))
        except json.JSONDecodeError:
            continue
        _collect_json_objects(payload, objects)
    return (
        parser.links,
        objects,
        parser.table_rows,
        parser.link_years,
    )


def _collect_json_objects(value: object, objects: list[Any]) -> None:
    if isinstance(value, dict):
        objects.append(value)
        for child in value.values():
            _collect_json_objects(child, objects)
    elif isinstance(value, list):
        for child in value:
            _collect_json_objects(child, objects)


def _json_types(value: Mapping[str, Any]) -> set[str]:
    raw = value.get("@type")
    if isinstance(raw, str):
        return {raw.casefold()}
    if isinstance(raw, list):
        return {
            item.casefold()
            for item in raw
            if isinstance(item, str)
        }
    return set()


def _find_json_object(
    objects: Sequence[Any],
    types: set[str],
) -> Mapping[str, Any] | None:
    for value in objects:
        if isinstance(value, dict) and _json_types(value) & types:
            return value
    return None


def _movie_release_year(movie: Mapping[str, Any]) -> int | None:
    for key in ("datePublished", "copyrightYear"):
        year = _year(movie.get(key), "web movie year")
        if year is not None:
            return year

    events = movie.get("releasedEvent") or movie.get("releaseEvent")
    if isinstance(events, dict):
        events = [events]
    if not isinstance(events, list):
        return None
    for event in events:
        if not isinstance(event, dict):
            continue
        for key in ("startDate", "datePublished", "copyrightYear"):
            year = _year(event.get(key), "web movie release year")
            if year is not None:
                return year
    return None


_TABLE_EPISODE_CODE_RE = re.compile(
    r"\bS(?P<season>\d{1,4})\s*E(?P<episode>\d{1,4})\b",
    re.IGNORECASE,
)
_TABLE_EPISODE_NUMBER_RE = re.compile(
    r"^(?:E(?:pisode)?\s*)?(?P<episode>\d{1,4})$",
    re.IGNORECASE,
)


def _episode_from_table_rows(
    rows: Sequence[Sequence[str]],
    query: LookupQuery,
) -> Mapping[str, Any] | None:
    for row in rows:
        cells = [cell.strip() for cell in row if cell.strip()]
        if not cells:
            continue
        season: int | None = None
        number: int | None = None
        title_index: int | None = None
        for index, cell in enumerate(cells[:4]):
            code = _TABLE_EPISODE_CODE_RE.search(cell)
            if code is not None:
                season = int(code.group("season"))
                number = int(code.group("episode"))
                title_index = index + 1
                break
        if number is None:
            numeric = [
                (index, int(match.group("episode")))
                for index, cell in enumerate(cells[:3])
                if (match := _TABLE_EPISODE_NUMBER_RE.fullmatch(cell))
                is not None
            ]
            if len(numeric) >= 2:
                # Try the cells as (season, episode) and reversed, since
                # column order varies between pages. Assigning each cell
                # independently broke whenever the two numbers were
                # equal: the season test matched twice and the episode
                # was never set, so every SxxExx with season == episode
                # -- S01E01 included -- failed to resolve.
                (first_index, first), (second_index, second) = numeric[:2]
                for season_value, episode_value in (
                    (first, second),
                    (second, first),
                ):
                    if (
                        season_value == query.season
                        and episode_value == query.episode
                    ):
                        season = season_value
                        number = episode_value
                        break
                title_index = max(first_index, second_index) + 1
            elif numeric:
                season = query.season
                number = numeric[0][1]
                title_index = numeric[0][0] + 1
        if number != query.episode:
            continue
        if season is not None and season != query.season:
            continue
        title = (
            cells[title_index]
            if title_index is not None and title_index < len(cells)
            else None
        )
        return {"name": title}
    return None


class PublicPageProvider(Provider):
    """Best-effort static HTML/JSON-LD fallback for public provider pages."""

    def __init__(
        self,
        provider: ProviderName,
        media_type: MediaType,
        *,
        http: HttpTransport | None = None,
    ) -> None:
        if provider == "tvdb" and media_type != "tv":
            raise MediaLookupError("TVDB web fallback supports TV series only")
        self.provider = provider
        self.media_type = media_type
        self.name = f"{provider}-web"
        self.http = http or HttpClient()
        self._pages: dict[
            str,
            tuple[
                list[tuple[str, str]],
                list[Any],
                list[list[str]],
                dict[int, int],
            ],
        ] = {}

    def _page(
        self,
        url: str,
    ) -> tuple[
        list[tuple[str, str]],
        list[Any],
        list[list[str]],
        dict[int, int],
    ]:
        cached = self._pages.get(url)
        if cached is None:
            cached = _page_data(url, self.http.get_text(url))
            self._pages[url] = cached
        return cached

    def search(self, query: LookupQuery) -> tuple[ProviderMatch, ...]:
        _validate_query(query, require_episode=False)
        if query.media_type != self.media_type:
            raise MediaLookupError("web fallback media type does not match query")
        if self.provider == "tmdb":
            url = (
                f"{_TMDB_WEB}/search?"
                f"{urllib.parse.urlencode({'query': query.title})}"
            )
            pattern = re.compile(
                rf"/{self.media_type}/\d+(?:-[^/?#]+)?"
            )
        else:
            url = (
                f"{_TVDB_WEB}/search?"
                f"{urllib.parse.urlencode({'query': query.title})}"
            )
            pattern = re.compile(r"/series/([^/?#]+)")

        links, _, _, link_years = self._page(url)
        matches: list[ProviderMatch] = []
        seen: set[str] = set()
        for index, (href, text) in enumerate(links):
            path = urllib.parse.urlsplit(href).path.rstrip("/")
            match = pattern.fullmatch(path)
            if match is None:
                continue
            identifier = (
                path.rsplit("/", 1)[-1].split("-", 1)[0]
                if self.provider == "tmdb"
                else match.group(1)
            )
            if (
                self.provider == "tvdb"
                and identifier.casefold() in _TVDB_NON_CONTENT_SLUGS
            ):
                continue
            if identifier in seen:
                continue
            seen.add(identifier)
            title_match = _TRAILING_YEAR_RE.fullmatch(text)
            if title_match is None:
                continue
            year = link_years.get(index)
            if year is None and title_match.group("year"):
                year = int(title_match.group("year"))
            matches.append(
                ProviderMatch(
                    provider=self.name,
                    identifier=identifier,
                    title=title_match.group("title").strip(),
                    year=year,
                    url_path=path,
                )
            )
            if len(matches) >= 20:
                break
        return tuple(matches)

    def details(
        self,
        match: ProviderMatch,
        query: LookupQuery,
    ) -> LookupResult:
        _validate_query(query)
        if query.media_type != self.media_type:
            raise MediaLookupError("web fallback media type does not match query")
        if self.provider == "tmdb":
            path = _tmdb_web_path(match, self.media_type)
            base = f"{_TMDB_WEB}{path}"
            identifier = _numeric_identifier(
                match.identifier,
                "TMDB web identifier",
            )
        else:
            slug = match.identifier.strip()
            if (
                re.fullmatch(r"[A-Za-z0-9._~-]+", slug) is None
                or slug in {".", ".."}
            ):
                raise ProviderRequestError(
                    "TVDB web identifier is invalid"
                )
            base = f"{_TVDB_WEB}/series/{slug}"
            identifier = slug
        _, objects, rows, _ = self._page(base)

        if query.media_type == "movie":
            movie = _find_json_object(
                objects,
                {"movie", "creativework"},
            )
            if movie is None:
                raise MediaLookupError(
                    "public page has no parseable movie metadata"
                )
            return LookupResult(
                provider=self.name,
                identifier=identifier,
                media_type="movie",
                title=_provider_title(movie.get("name"), "web movie title"),
                year=_movie_release_year(movie),
            )

        series = _find_json_object(
            objects,
            {"tvseries", "tvshow", "creativework"},
        )
        title = (
            _provider_title(series.get("name"), "web series title")
            if series is not None
            else match.title
        )
        year = (
            _year(
                series.get("startDate") or series.get("datePublished"),
                "web series year",
            )
            if series is not None
            else match.year
        )
        episode = self._find_episode(objects, query)
        if episode is None:
            episode = _episode_from_table_rows(rows, query)
        if episode is None and self.provider == "tmdb":
            season_url = f"{base}/season/{query.season}"
            _, season_objects, season_rows, _ = self._page(season_url)
            episode = self._find_episode(season_objects, query)
            if episode is None:
                episode = _episode_from_table_rows(season_rows, query)
        elif episode is None:
            season_url = (
                f"{base}/seasons/official/{query.season}"
            )
            _, season_objects, season_rows, _ = self._page(season_url)
            episode = self._find_episode(season_objects, query)
            if episode is None:
                episode = _episode_from_table_rows(season_rows, query)
        if episode is None:
            raise MediaLookupError(
                "public page has no parseable episode metadata"
            )
        return LookupResult(
            provider=self.name,
            identifier=identifier,
            media_type="tv",
            title=title,
            year=year,
            season=query.season,
            episode=query.episode,
            episode_title=_optional_provider_title(
                episode.get("name"),
                "web episode title",
            ),
        )

    @staticmethod
    def _find_episode(
        objects: Sequence[Any],
        query: LookupQuery,
    ) -> Mapping[str, Any] | None:
        for value in objects:
            if not isinstance(value, dict):
                continue
            if not (_json_types(value) & {"tvepisode", "episode"}):
                continue
            number = _optional_int(
                value.get("episodeNumber"),
                "web episode number",
            )
            season = _optional_int(
                value.get("seasonNumber"),
                "web season number",
            )
            if season is None:
                part = value.get("partOfSeason")
                if isinstance(part, dict):
                    season = _optional_int(
                        part.get("seasonNumber"),
                        "web season number",
                    )
            if number == query.episode and (
                season is None or season == query.season
            ):
                return value
        return None


def _search_key(provider: str, query: LookupQuery) -> str:
    return json.dumps(
        [
            provider,
            query.media_type,
            query.title.casefold(),
            query.year,
        ],
        separators=(",", ":"),
    )


def _select_match(
    query: LookupQuery,
    matches: Sequence[ProviderMatch],
    selector: Selector | None,
    *,
    year_tolerance: int = 0,
) -> ProviderMatch:
    if not matches:
        raise MediaLookupError(f"no provider match for {query.title!r}")
    wanted = _normalized_title(query.title)
    exact = [
        match
        for match in matches
        if _normalized_title(match.title) == wanted
    ]
    if query.year is not None:
        automatic = [
            match for match in exact if match.year == query.year
        ]
        if len(automatic) == 1:
            return automatic[0]
        adjacent = [
            match
            for match in exact
            if match.year is not None
            and abs(match.year - query.year) <= year_tolerance
        ]
        if year_tolerance and len(adjacent) == 1:
            return adjacent[0]
    elif len(exact) == 1:
        return exact[0]

    if selector is None:
        raise MediaLookupError(
            f"provider results for {query.title!r} are ambiguous"
        )
    selected = selector(tuple(matches))
    if selected not in matches:
        raise LookupCancelled("selected lookup match is not in the results")
    return selected


# Matching a title that carries no SxxEyy. The series must match closely,
# since every episode of a wrong series is a chance for a false episode
# match. An episode at or above the automatic score, and clear of the
# runner-up by the margin, is taken without asking; anything else above
# the prompt score is offered for a choice.
_SERIES_MATCH_SCORE = 0.85
_EPISODE_AUTOMATIC_SCORE = 0.9
_EPISODE_AUTOMATIC_MARGIN = 0.05
_EPISODE_PROMPT_SCORE = 0.6
_MAX_SERIES_CANDIDATES = 3
_MAX_EPISODE_CHOICES = 5
_TITLE_SECTION_RE = re.compile(r"\s+-\s+")
_TRAILING_QUALIFIER_RE = re.compile(r"\s*\([^()]*\)\s*$")
_APOSTROPHE_RE = re.compile(r"['’‘`]")
_NON_WORD_RE = re.compile(r"[\W_]+")


def _match_key(value: str) -> str:
    """Fold a title to compare it loosely.

    Accents, case, apostrophes and other punctuation, "&" against
    "and", and spacing all vary between a site's upload title and the
    provider's listing without making them different titles.
    """

    decomposed = unicodedata.normalize("NFKD", value)
    text = "".join(
        character
        for character in decomposed
        if not unicodedata.combining(character)
    )
    text = text.casefold().replace("&", " and ")
    text = _APOSTROPHE_RE.sub("", text)
    return " ".join(_NON_WORD_RE.sub(" ", text).split())


def title_similarity(left: str, right: str) -> float:
    """Score two titles from 0 to 1, 1 meaning equal once folded."""

    left_key = _match_key(left)
    right_key = _match_key(right)
    if not left_key or not right_key:
        return 0.0
    if left_key == right_key:
        return 1.0
    return difflib.SequenceMatcher(None, left_key, right_key).ratio()


def _series_similarity(wanted: str, candidate: str) -> float:
    # Providers tell apart series sharing a name with a trailing "(1983)"
    # or "(US)", which an upload title never carries.
    return max(
        title_similarity(wanted, candidate),
        title_similarity(
            wanted,
            _TRAILING_QUALIFIER_RE.sub("", candidate),
        ),
    )


@dataclass(frozen=True)
class TitleSplit:
    """One reading of an unnumbered title as series and episode."""

    series: str
    episode_title: str
    year: int | None = None


def unnumbered_title_splits(cleaned_title: str) -> tuple[TitleSplit, ...]:
    """List the ways a "Series - Episode" title can be read.

    Both orders are offered at every " - ", since an upload names the
    series first or last as the site pleases ("Series - Episode" from
    one, "Episode - Series" from another), and either side may hold a
    dash of its own.
    """

    sections = _TITLE_SECTION_RE.split(" ".join(cleaned_title.split()))
    splits: list[TitleSplit] = []
    for index in range(1, len(sections)):
        left = " - ".join(sections[:index]).strip()
        right = " - ".join(sections[index:]).strip()
        for series, episode_title in ((left, right), (right, left)):
            if not series or not episode_title:
                continue
            match = _TRAILING_YEAR_RE.fullmatch(series)
            year_text = match.group("year") if match is not None else None
            split = TitleSplit(
                series=(
                    match.group("title").strip()
                    if match is not None
                    else series
                ),
                episode_title=episode_title,
                year=int(year_text) if year_text else None,
            )
            if split not in splits:
                splits.append(split)
    return tuple(splits)


@dataclass(frozen=True)
class _EpisodeCandidate:
    score: float
    series_score: float
    result: LookupResult


def _episode_identity(result: LookupResult) -> tuple[object, ...]:
    return (
        result.provider,
        result.identifier,
        result.season,
        result.episode,
    )


class LookupService:
    """Resolve cleaned titles through API providers and optional web fallback."""

    def __init__(
        self,
        media_type: MediaType,
        *,
        provider: Provider | None,
        provider_name: ProviderName,
        fallback: Provider | None = None,
        selector: Selector | None = None,
        configuration_error: str | None = None,
        episode_selector: EpisodeSelector | None = None,
    ) -> None:
        self.media_type: MediaType = media_type
        self.provider_name = provider_name
        self.provider = provider
        self.fallback = fallback
        self.selector = selector
        self.episode_selector = episode_selector
        self.configuration_error = configuration_error
        self._resolved: dict[str, LookupResult] = {}
        self._matches: dict[str, tuple[ProviderMatch, ...]] = {}
        self._search_errors: dict[str, MediaLookupError] = {}
        self._selections: dict[str, ProviderMatch] = {}
        self._unnumbered: dict[str, LookupResult | EpisodeNotMatched] = {}
        self._confirmed_series: set[str] = set()

    def resolve_title(self, cleaned_title: str) -> str:
        return self.resolve_name(cleaned_title).display_title

    def resolve_name(self, cleaned_title: str) -> TitleMetadata:
        try:
            query = parse_cleaned_title(cleaned_title, self.media_type)
        except MediaLookupError:
            if self.media_type != "tv" or not cleaned_title.strip():
                raise
            result = self.resolve_unnumbered(cleaned_title)
        else:
            result = self.resolve(query)
        return TitleMetadata(
            display_title=result.display_title,
            provider=result.provider,
            identifier=result.identifier,
        )

    def resolve(self, query: LookupQuery) -> LookupResult:
        _validate_query(query, require_episode=False)
        if query.media_type != self.media_type:
            raise MediaLookupError("lookup media type does not match service")
        key = query.cache_key(self.provider_name)
        cached = self._resolved.get(key)
        if cached is not None:
            return cached

        attempts = [
            provider
            for provider in (self.provider, self.fallback)
            if provider is not None
        ]
        errors: list[str] = []
        if not attempts:
            raise MediaLookupError(
                self.configuration_error
                or f"{self.provider_name} credentials are not configured"
            )

        for provider in attempts:
            search_key = _search_key(provider.name, query)
            search_error = self._search_errors.get(search_key)
            if search_error is not None:
                errors.append(str(search_error))
                continue
            matches = self._matches.get(search_key)
            if matches is None:
                try:
                    matches = provider.search(query)
                except MediaLookupError as error:
                    self._search_errors[search_key] = error
                    errors.append(str(error))
                    continue
                self._matches[search_key] = matches
            if not matches:
                errors.append(
                    f"{provider.name} has no match for {query.title!r}"
                )
                continue
            selected = self._selections.get(search_key)
            if selected is None:
                selected = _select_match(
                    query,
                    matches,
                    self.selector,
                    year_tolerance=(
                        1
                        if provider.name in {"tmdb", "tmdb-web"}
                        else 0
                    ),
                )
                self._selections[search_key] = selected
            try:
                result = provider.details(selected, query)
            except MediaLookupError as error:
                errors.append(str(error))
                continue
            self._resolved[key] = result
            return result

        detail = "; ".join(errors) if errors else "no usable provider result"
        raise MediaLookupError(
            f"cannot resolve {query.title!r} with {self.provider_name}: {detail}"
        )

    def resolve_unnumbered(self, cleaned_title: str) -> LookupResult:
        """Find the episode a "Series - Episode" title names.

        Each reading of the title as series and episode is searched for
        a closely matching series, whose episodes are then compared with
        the episode title. One clear match is taken; several, or one
        that is only close, go to the episode selector; none, or a
        declined choice, raise ``EpisodeNotMatched``. The outcome is
        cached, so a subtitle beside the video asks nothing again.

        Transport and credential failures still raise as ordinary lookup
        errors: they say nothing about this file and would fail the
        next one too.
        """

        key = " ".join(cleaned_title.split()).casefold()
        cached = self._unnumbered.get(key)
        if isinstance(cached, EpisodeNotMatched):
            raise cached
        if cached is not None:
            return cached
        try:
            result = self._match_unnumbered(cleaned_title)
        except EpisodeNotMatched as error:
            self._unnumbered[key] = error
            raise
        self._unnumbered[key] = result
        return result

    def _match_unnumbered(self, cleaned_title: str) -> LookupResult:
        splits = unnumbered_title_splits(cleaned_title)
        if not splits:
            raise EpisodeNotMatched(
                f"{cleaned_title!r} has no SxxEyy and no "
                "'Series - Episode' title to match"
            )
        providers = [
            provider
            for provider in (self.provider, self.fallback)
            if provider is not None
        ]
        if not providers:
            raise MediaLookupError(
                self.configuration_error
                or f"{self.provider_name} credentials are not configured"
            )
        # A series confirmed by an earlier file goes first, so a folder
        # of one web series does not search each episode title as a
        # series name once the series is known.
        ordered = sorted(
            splits,
            key=lambda split: (
                _normalized_title(split.series) not in self._confirmed_series
            ),
        )

        candidates: dict[tuple[object, ...], _EpisodeCandidate] = {}
        reasons: list[str] = []
        for split in ordered:
            for provider in providers:
                self._score_split(provider, split, candidates, reasons)
            if self._automatic(candidates) is not None:
                break

        ranked = sorted(
            candidates.values(),
            key=lambda candidate: (candidate.score, candidate.series_score),
            reverse=True,
        )
        if not ranked:
            detail = f": {'; '.join(reasons)}" if reasons else ""
            raise EpisodeNotMatched(
                f"no {self.provider_name} episode matches "
                f"{cleaned_title!r}{detail}"
            )
        automatic = self._automatic(candidates)
        if automatic is not None:
            selected = automatic
        else:
            choices = tuple(
                candidate.result
                for candidate in ranked[:_MAX_EPISODE_CHOICES]
            )
            if self.episode_selector is None:
                raise EpisodeNotMatched(
                    f"{cleaned_title!r} matches more than one "
                    f"{self.provider_name} episode loosely"
                )
            chosen = self.episode_selector(cleaned_title, choices)
            if chosen is None:
                raise EpisodeNotMatched("no episode chosen")
            if chosen not in choices:
                raise EpisodeNotMatched(
                    "the chosen episode is not among the matches"
                )
            selected = chosen
        self._confirmed_series.add(_normalized_title(selected.title))
        for split in splits:
            if _series_similarity(split.series, selected.title) >= (
                _SERIES_MATCH_SCORE
            ):
                self._confirmed_series.add(_normalized_title(split.series))
        return selected

    def _score_split(
        self,
        provider: Provider,
        split: TitleSplit,
        candidates: dict[tuple[object, ...], _EpisodeCandidate],
        reasons: list[str],
    ) -> None:
        query = LookupQuery("tv", split.series, year=split.year)
        search_key = _search_key(provider.name, query)
        matches = self._matches.get(search_key)
        if matches is None:
            search_error = self._search_errors.get(search_key)
            if search_error is not None:
                reasons.append(str(search_error))
                return
            try:
                matches = provider.search(query)
            except ProviderRequestError:
                raise
            except MediaLookupError as error:
                self._search_errors[search_key] = error
                reasons.append(str(error))
                return
            self._matches[search_key] = matches

        series = sorted(
            (
                (_series_similarity(split.series, match.title), match)
                for match in matches
                if split.year is None or match.year in {None, split.year}
            ),
            key=lambda scored: scored[0],
            reverse=True,
        )
        series = [
            scored for scored in series if scored[0] >= _SERIES_MATCH_SCORE
        ][:_MAX_SERIES_CANDIDATES]
        for series_score, match in series:
            try:
                episodes = provider.episodes(match)
            except ProviderRequestError:
                raise
            except MediaLookupError as error:
                if str(error) not in reasons:
                    reasons.append(str(error))
                continue
            for episode in episodes:
                if not episode.episode_title:
                    continue
                score = title_similarity(
                    split.episode_title,
                    episode.episode_title,
                )
                if score < _EPISODE_PROMPT_SCORE:
                    continue
                identity = _episode_identity(episode)
                previous = candidates.get(identity)
                if previous is None or (score, series_score) > (
                    previous.score,
                    previous.series_score,
                ):
                    candidates[identity] = _EpisodeCandidate(
                        score=score,
                        series_score=series_score,
                        result=episode,
                    )

    @staticmethod
    def _automatic(
        candidates: Mapping[tuple[object, ...], _EpisodeCandidate],
    ) -> LookupResult | None:
        ranked = sorted(
            (candidate.score for candidate in candidates.values()),
            reverse=True,
        )
        if not ranked or ranked[0] < _EPISODE_AUTOMATIC_SCORE:
            return None
        runner_up = ranked[1] if len(ranked) > 1 else 0.0
        if ranked[0] - runner_up < _EPISODE_AUTOMATIC_MARGIN:
            return None
        return next(
            candidate.result
            for candidate in candidates.values()
            if candidate.score == ranked[0]
        )


def _default_credential_path(name: str) -> Path | None:
    """Return the fallback path for a credential, if one resolves.

    ``Path.home()`` raises ``RuntimeError`` when neither ``HOME`` nor a
    passwd entry resolves, which happens in containers and in systemd
    units using ``ProtectHome``. There is then simply no default
    location, which is not itself an error: the caller goes on to report
    the credential as missing.
    """

    config_home = os.environ.get("XDG_CONFIG_HOME", "").strip()
    if config_home:
        root = Path(config_home)
    else:
        try:
            root = Path.home() / ".config"
        except RuntimeError:
            return None
    return root / "media-tool" / name.lower().replace("_", "-")


def _credential_from_environment(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    if value:
        return value

    file_name = f"{name}_FILE"
    file_path = os.environ.get(file_name, "").strip()
    if not file_path:
        path = _default_credential_path(name)
        if path is None:
            return None
        try:
            value = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        except OSError as error:
            raise MediaLookupError(
                f"cannot read {name} credential file {str(path)!r}: {error}"
            ) from error
        if not value:
            raise MediaLookupError(f"{name} credential file {str(path)!r} is empty")
        return value

    try:
        value = Path(file_path).read_text(encoding="utf-8").strip()
    except OSError as error:
        raise MediaLookupError(
            f"cannot read {file_name} {file_path!r}: {error}"
        ) from error
    if not value:
        raise MediaLookupError(f"{file_name} {file_path!r} is empty")
    return value


def _optional_credential_from_environment(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    if value:
        return value
    file_name = f"{name}_FILE"
    file_path = os.environ.get(file_name, "").strip()
    if file_path:
        return _credential_from_environment(name)
    path = _default_credential_path(name)
    if path is None:
        return None
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def _tmdb_from_environment(
    http: HttpTransport | None,
) -> TmdbProvider | None:
    errors: list[str] = []
    token = key = None
    try:
        token = _credential_from_environment("TMDB_READ_ACCESS_TOKEN")
    except MediaLookupError as error:
        errors.append(str(error))
    try:
        key = _credential_from_environment("TMDB_API_KEY")
    except MediaLookupError as error:
        errors.append(str(error))
    if not token and not key:
        if errors:
            raise MediaLookupError("; ".join(errors))
        return None
    return TmdbProvider(
        read_access_token=token or None,
        api_key=key or None,
        http=http,
    )


def _tvdb_from_environment(
    http: HttpTransport | None,
) -> TvdbProvider | None:
    key = _credential_from_environment("TVDB_API_KEY")
    if not key:
        return None
    pin = _optional_credential_from_environment("TVDB_PIN")
    return TvdbProvider(api_key=key, pin=pin, http=http)


def create_lookup_service(
    media_type: MediaType,
    provider_name: ProviderName,
    *,
    web_fallback: bool = False,
    selector: Selector | None = None,
    http: HttpTransport | None = None,
    episode_selector: EpisodeSelector | None = None,
) -> LookupService:
    """Create a configured lookup service without performing network I/O."""

    if provider_name == "tvdb" and media_type != "tv":
        raise MediaLookupError("TVDB lookup supports TV series only")
    if provider_name == "tmdb":
        provider = _tmdb_from_environment(http)
        hint = (
            "set TMDB_READ_ACCESS_TOKEN, TMDB_READ_ACCESS_TOKEN_FILE, "
            "TMDB_API_KEY, or TMDB_API_KEY_FILE, or create "
            "tmdb-read-access-token or tmdb-api-key under "
            "$XDG_CONFIG_HOME/media-tool"
        )
    elif provider_name == "tvdb":
        provider = _tvdb_from_environment(http)
        hint = (
            "set TVDB_API_KEY or TVDB_API_KEY_FILE, or create "
            "tvdb-api-key under $XDG_CONFIG_HOME/media-tool; "
            "TVDB_PIN/TVDB_PIN_FILE is optional"
        )
    else:
        raise MediaLookupError(f"unsupported provider {provider_name!r}")

    fallback = (
        PublicPageProvider(provider_name, media_type, http=http)
        if web_fallback
        else None
    )
    if provider is None and fallback is None:
        raise MediaLookupError(
            f"{provider_name} credentials are not configured; {hint}"
        )
    return LookupService(
        media_type,
        provider=provider,
        provider_name=provider_name,
        fallback=fallback,
        selector=selector,
        episode_selector=episode_selector,
    )


__all__ = [
    "EpisodeNotMatched",
    "EpisodeSelector",
    "HttpClient",
    "HttpTransport",
    "LookupCancelled",
    "LookupQuery",
    "LookupResult",
    "LookupService",
    "MediaLookupError",
    "MediaType",
    "Provider",
    "ProviderMatch",
    "ProviderName",
    "ProviderRequestError",
    "PublicPageProvider",
    "Selector",
    "TmdbProvider",
    "TitleSplit",
    "TvdbProvider",
    "create_lookup_service",
    "parse_cleaned_title",
    "title_similarity",
    "unnumbered_title_splits",
]
