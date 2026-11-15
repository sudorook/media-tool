# SPDX-FileCopyrightText: 2026 sudorook <daemon@nullcodon.com>
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Optional TMDB/TVDB title metadata lookup with explicit web fallback."""

from __future__ import annotations

import builtins
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Literal

from .naming import TitleMetadata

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


class LookupError(ValueError):
    """Raised when requested provider metadata cannot be obtained safely."""


class LookupCancelled(LookupError):
    """Raised when an ambiguous match is not selected."""


class ProviderRequestError(LookupError):
    """Raised for HTTP, transport, or response-decoding failures."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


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
            raise LookupError("TV lookup result has no season or episode")
        title = f"{title} S{self.season:02d}E{self.episode:02d}"
        if self.episode_title:
            title = f"{title} - {self.episode_title.strip()}"
        return title


Selector = Callable[[tuple[ProviderMatch, ...]], ProviderMatch]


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


def _safe_url(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit(
        (parts.scheme, parts.netloc, parts.path, "", "")
    )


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
        except builtins.LookupError as error:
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


def parse_cleaned_title(title: str, media_type: MediaType) -> LookupQuery:
    """Parse the offline-cleaned title into a provider query."""

    cleaned = " ".join(title.split())
    if not cleaned:
        raise LookupError("lookup title is empty")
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
            raise LookupError(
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


class TmdbProvider(Provider):
    """TMDB v3 API adapter for movies and TV series."""

    name = "tmdb"

    def __init__(
        self,
        *,
        read_access_token: str | None = None,
        api_key: str | None = None,
        http: HttpClient | None = None,
    ) -> None:
        self.read_access_token = read_access_token
        self.api_key = api_key
        self.http = http or HttpClient()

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
            raise LookupError("TMDB credentials are not configured")
        url = f"{_TMDB_BASE}{path}?{urllib.parse.urlencode(query)}"
        return self.http.get_json(url, headers=headers)

    def search(self, query: LookupQuery) -> tuple[ProviderMatch, ...]:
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
        if query.media_type == "movie":
            payload = _require_object(
                self._json(f"/3/movie/{match.identifier}"),
                "TMDB movie response",
            )
            return LookupResult(
                provider=self.name,
                identifier=match.identifier,
                media_type="movie",
                title=_provider_title(payload.get("title"), "TMDB title"),
                year=_year(payload.get("release_date"), "TMDB year"),
            )

        if query.season is None or query.episode is None:
            raise LookupError("TV lookup requires a season and episode")
        series = _require_object(
            self._json(f"/3/tv/{match.identifier}"),
            "TMDB series response",
        )
        season = _require_object(
            self._json(
                f"/3/tv/{match.identifier}/season/{query.season}"
            ),
            "TMDB season response",
        )
        episodes = _require_list(
            season.get("episodes"),
            "TMDB season episodes",
        )
        for raw in episodes:
            episode = _require_object(raw, "TMDB episode")
            number = _optional_int(
                episode.get("episode_number"),
                "TMDB episode number",
            )
            if number != query.episode:
                continue
            return LookupResult(
                provider=self.name,
                identifier=match.identifier,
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
        raise LookupError(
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
        http: HttpClient | None = None,
    ) -> None:
        self.api_key = api_key
        self.pin = pin
        self.http = http or HttpClient()
        self._token: str | None = None
        self._series_details: dict[str, Mapping[str, Any]] = {}
        self._season_episodes: dict[
            tuple[str, int],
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
        if query.media_type != "tv":
            raise LookupError("TVDB lookup supports TV series only")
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

    def details(
        self,
        match: ProviderMatch,
        query: LookupQuery,
    ) -> LookupResult:
        if query.media_type != "tv":
            raise LookupError("TVDB lookup supports TV series only")
        if query.season is None or query.episode is None:
            raise LookupError("TV lookup requires a season and episode")
        series_data = self._series_details.get(match.identifier)
        if series_data is None:
            series = _require_object(
                self._json(
                    f"/series/{match.identifier}/extended",
                    {"short": "true"},
                ),
                "TVDB series response",
            )
            series_data = _require_object(
                series.get("data"),
                "TVDB series data",
            )
            self._series_details[match.identifier] = series_data

        season_key = (match.identifier, query.season)
        episodes = self._season_episodes.get(season_key)
        if episodes is None:
            collected: list[Mapping[str, Any]] = []
            next_url: str | None = None
            followed: set[str] = set()
            while True:
                if next_url is None:
                    payload = self._json(
                        f"/series/{match.identifier}/episodes/default",
                        {"page": 0, "season": query.season},
                    )
                else:
                    if next_url in followed:
                        raise ProviderRequestError(
                            "TVDB episode pagination repeats a page"
                        )
                    followed.add(next_url)
                    payload = self._json(next_url)
                response = _require_object(
                    payload,
                    "TVDB episode response",
                )
                episode_data = _require_object(
                    response.get("data"),
                    "TVDB episode data",
                )
                collected.extend(
                    _require_object(raw, "TVDB episode")
                    for raw in _require_list(
                        episode_data.get("episodes"),
                        "TVDB episodes",
                    )
                )
                links_value = episode_data.get("links")
                if links_value is None:
                    break
                links = _require_object(
                    links_value,
                    "TVDB episode links",
                )
                next_url = _tvdb_next_page(links.get("next"))
                if next_url is None:
                    break
            episodes = tuple(collected)
            self._season_episodes[season_key] = episodes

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
                title=_provider_title(
                    series_data.get("name"),
                    "TVDB series title",
                ),
                year=_year(series_data.get("year"), "TVDB series year"),
                season=query.season,
                episode=query.episode,
                episode_title=_optional_provider_title(
                    episode.get("name"),
                    "TVDB episode title",
                ),
            )
        raise LookupError(
            f"TVDB has no episode {query.season}x{query.episode}"
        )


def _tvdb_next_page(value: object) -> str | None:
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
    return link


def _tvdb_identifier(item: Mapping[str, Any]) -> str | None:
    for field in ("tvdb_id", "id"):
        value = item.get(field)
        if value is None:
            continue
        text = str(value).strip()
        if text.isdecimal():
            return text
        match = re.search(r"(\d+)$", text)
        if match is not None:
            return match.group(1)
    return None


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self.link_years: dict[int, int] = {}
        self.json_scripts: list[str] = []
        self._href: str | None = None
        self._text: list[str] = []
        self._last_link_index: int | None = None
        self._script_type: str | None = None
        self._script: list[str] = []
        self._release_date_tag: str | None = None
        self._release_date_text: list[str] = []

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        attributes = dict(attrs)
        if tag.casefold() == "a":
            self._href = attributes.get("href")
            self._text = []
        elif tag.casefold() == "script":
            script_type = (attributes.get("type") or "").casefold()
            if "ld+json" in script_type:
                self._script_type = script_type
                self._script = []
        if "release_date" in (attributes.get("class") or "").split():
            self._release_date_tag = tag.casefold()
            self._release_date_text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)
        if self._script_type is not None:
            self._script.append(data)
        if self._release_date_tag is not None:
            self._release_date_text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.casefold() == "a" and self._href is not None:
            text = " ".join("".join(self._text).split())
            if text:
                self.links.append((self._href, text))
                self._last_link_index = len(self.links) - 1
            self._href = None
            self._text = []
        elif tag.casefold() == "script" and self._script_type is not None:
            self.json_scripts.append("".join(self._script))
            self._script_type = None
            self._script = []
        if (
            self._release_date_tag is not None
            and tag.casefold() == self._release_date_tag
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
        raise LookupError(f"cannot parse public page {_safe_url(url)}") from error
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


def _page_parts(url: str, html: str) -> tuple[list[tuple[str, str]], list[Any]]:
    parser = _parse_page(url, html)
    objects: list[Any] = []
    for script in parser.json_scripts:
        try:
            payload = json.loads(_strip_json_ld_wrapper(script))
        except json.JSONDecodeError:
            continue
        _collect_json_objects(payload, objects)
    return parser.links, objects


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
    for field in ("datePublished", "copyrightYear"):
        year = _year(movie.get(field), "web movie year")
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
        for field in ("startDate", "datePublished", "copyrightYear"):
            year = _year(event.get(field), "web movie release year")
            if year is not None:
                return year
    return None


class PublicPageProvider(Provider):
    """Best-effort static HTML/JSON-LD fallback for public provider pages."""

    def __init__(
        self,
        provider: ProviderName,
        media_type: MediaType,
        *,
        http: HttpClient | None = None,
    ) -> None:
        if provider == "tvdb" and media_type != "tv":
            raise LookupError("TVDB web fallback supports TV series only")
        self.provider = provider
        self.media_type = media_type
        self.name = f"{provider}-web"
        self.http = http or HttpClient()

    def search(self, query: LookupQuery) -> tuple[ProviderMatch, ...]:
        if query.media_type != self.media_type:
            raise LookupError("web fallback media type does not match query")
        if self.provider == "tmdb":
            url = (
                f"{_TMDB_WEB}/search?"
                f"{urllib.parse.urlencode({'query': query.title})}"
            )
            pattern = (
                re.compile(r"/movie/(\d+)")
                if self.media_type == "movie"
                else re.compile(r"/tv/(\d+)")
            )
        else:
            url = (
                f"{_TVDB_WEB}/search?"
                f"{urllib.parse.urlencode({'query': query.title})}"
            )
            pattern = re.compile(r"/series/([^/?#]+)")

        parser = _parse_page(url, self.http.get_text(url))
        links = parser.links
        matches: list[ProviderMatch] = []
        seen: set[str] = set()
        for index, (href, text) in enumerate(links):
            path = urllib.parse.urlsplit(href).path.rstrip("/")
            match = pattern.fullmatch(path)
            if match is None:
                continue
            identifier = match.group(1)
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
            year = parser.link_years.get(index)
            if year is None and title_match.group("year"):
                year = int(title_match.group("year"))
            matches.append(
                ProviderMatch(
                    provider=self.name,
                    identifier=identifier,
                    title=title_match.group("title").strip(),
                    year=year,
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
        if self.provider == "tmdb":
            base = (
                f"{_TMDB_WEB}/{self.media_type}/{match.identifier}"
            )
        else:
            base = f"{_TVDB_WEB}/series/{match.identifier}"
        _, objects = _page_parts(base, self.http.get_text(base))

        if query.media_type == "movie":
            movie = _find_json_object(
                objects,
                {"movie", "creativework"},
            )
            if movie is None:
                raise LookupError(
                    "public page has no parseable movie metadata"
                )
            return LookupResult(
                provider=self.name,
                identifier=match.identifier,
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
        if episode is None and self.provider == "tmdb":
            season_url = f"{base}/season/{query.season}"
            _, season_objects = _page_parts(
                season_url,
                self.http.get_text(season_url),
            )
            episode = self._find_episode(season_objects, query)
        elif episode is None:
            season_url = (
                f"{base}/seasons/official/{query.season}"
            )
            _, season_objects = _page_parts(
                season_url,
                self.http.get_text(season_url),
            )
            episode = self._find_episode(season_objects, query)
        if episode is None:
            raise LookupError(
                "public page has no parseable episode metadata"
            )
        return LookupResult(
            provider=self.name,
            identifier=match.identifier,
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
        raise LookupError(f"no provider match for {query.title!r}")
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
        raise LookupError(
            f"provider results for {query.title!r} are ambiguous"
        )
    selected = selector(tuple(matches))
    if selected not in matches:
        raise LookupCancelled("selected lookup match is not in the results")
    return selected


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
    ) -> None:
        self.media_type: MediaType = media_type
        self.provider_name = provider_name
        self.provider = provider
        self.fallback = fallback
        self.selector = selector
        self.configuration_error = configuration_error
        self._resolved: dict[str, LookupResult] = {}
        self._matches: dict[str, tuple[ProviderMatch, ...]] = {}
        self._selections: dict[str, ProviderMatch] = {}

    def resolve_title(self, cleaned_title: str) -> str:
        return self.resolve_name(cleaned_title).display_title

    def resolve_name(self, cleaned_title: str) -> TitleMetadata:
        query = parse_cleaned_title(cleaned_title, self.media_type)
        result = self.resolve(query)
        return TitleMetadata(
            display_title=result.display_title,
            provider=result.provider,
            identifier=result.identifier,
        )

    def resolve(self, query: LookupQuery) -> LookupResult:
        if query.media_type != self.media_type:
            raise LookupError("lookup media type does not match service")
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
            raise LookupError(
                self.configuration_error
                or f"{self.provider_name} credentials are not configured"
            )

        for provider in attempts:
            search_key = _search_key(provider.name, query)
            matches = self._matches.get(search_key)
            if matches is None:
                try:
                    matches = provider.search(query)
                except LookupError as error:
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
            except LookupError as error:
                errors.append(str(error))
                continue
            self._resolved[key] = result
            return result

        detail = "; ".join(errors) if errors else "no usable provider result"
        raise LookupError(
            f"cannot resolve {query.title!r} with {self.provider_name}: {detail}"
        )


def _default_credential_path(name: str) -> Path:
    config_home = os.environ.get("XDG_CONFIG_HOME", "").strip()
    root = Path(config_home) if config_home else Path.home() / ".config"
    return root / "media-tool" / name.lower().replace("_", "-")


def _credential_from_environment(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    if value:
        return value

    file_name = f"{name}_FILE"
    file_path = os.environ.get(file_name, "").strip()
    if not file_path:
        path = _default_credential_path(name)
        try:
            value = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return None
        except OSError as error:
            raise LookupError(
                f"cannot read {name} credential file {str(path)!r}: {error}"
            ) from error
        if not value:
            raise LookupError(f"{name} credential file {str(path)!r} is empty")
        return value

    try:
        value = Path(file_path).read_text(encoding="utf-8").strip()
    except OSError as error:
        raise LookupError(
            f"cannot read {file_name} {file_path!r}: {error}"
        ) from error
    if not value:
        raise LookupError(f"{file_name} {file_path!r} is empty")
    return value


def _tmdb_from_environment(
    http: HttpClient | None,
) -> TmdbProvider | None:
    token = _credential_from_environment("TMDB_READ_ACCESS_TOKEN")
    key = _credential_from_environment("TMDB_API_KEY")
    if not token and not key:
        return None
    return TmdbProvider(
        read_access_token=token or None,
        api_key=key or None,
        http=http,
    )


def _tvdb_from_environment(
    http: HttpClient | None,
) -> TvdbProvider | None:
    key = _credential_from_environment("TVDB_API_KEY")
    if not key:
        return None
    pin = _credential_from_environment("TVDB_PIN")
    return TvdbProvider(api_key=key, pin=pin, http=http)


def create_lookup_service(
    media_type: MediaType,
    provider_name: ProviderName,
    *,
    web_fallback: bool = False,
    selector: Selector | None = None,
    http: HttpClient | None = None,
) -> LookupService:
    """Create a configured lookup service without performing network I/O."""

    if provider_name == "tvdb" and media_type != "tv":
        raise LookupError("TVDB lookup supports TV series only")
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
            "tvdb-api-key under $XDG_CONFIG_HOME/media-tool"
        )
    else:
        raise LookupError(f"unsupported provider {provider_name!r}")

    fallback = (
        PublicPageProvider(provider_name, media_type, http=http)
        if web_fallback
        else None
    )
    if provider is None and fallback is None:
        raise LookupError(f"{provider_name} credentials are not configured; {hint}")
    return LookupService(
        media_type,
        provider=provider,
        provider_name=provider_name,
        fallback=fallback,
        selector=selector,
    )


__all__ = [
    "HttpClient",
    "LookupCancelled",
    "LookupError",
    "LookupQuery",
    "LookupResult",
    "LookupService",
    "MediaType",
    "Provider",
    "ProviderMatch",
    "ProviderName",
    "ProviderRequestError",
    "PublicPageProvider",
    "Selector",
    "TmdbProvider",
    "TvdbProvider",
    "create_lookup_service",
    "parse_cleaned_title",
]
