"""Client for the GitHub API that returns complete data or raises an error."""

import logging
import os
import random
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx
import yaml

logger = logging.getLogger(__name__)

# Reset times have one-second precision, so wait slightly past them.
_RESET_MARGIN_SECONDS = 1

_GRAPHQL_PATH = "/graphql"


class GitHubError(Exception):
    """A request failed for good. Any data collected for the same call is discarded.

    `status` is the HTTP status if GitHub answered and the error is not worth retrying.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class GitHubConfig:
    """Client settings, see `configs/github.yaml`."""

    base_url: str
    api_version: str
    timeout_seconds: float
    max_attempts: int
    backoff_base_seconds: float
    backoff_max_seconds: float
    rate_limit_wait_seconds: float
    quota_reserve: int

    @classmethod
    def from_yaml(cls, path: Path) -> "GitHubConfig":
        """Load settings. A missing or unknown key raises TypeError."""
        return cls(**yaml.safe_load(path.read_text()))


@dataclass(frozen=True)
class GitHubResponse:
    """One response. If `modified` is False, nothing changed and `data` is None."""

    data: Any
    etag: str | None
    modified: bool


class GitHubClient:
    """Sends read requests one at a time, staying inside GitHub's rate limits."""

    def __init__(
        self,
        config: GitHubConfig,
        token: str,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        token = token.strip()
        # Checked here because an HTTP library error about a bad header would print the token.
        if not token or not token.isascii() or not token.isprintable() or " " in token:
            raise GitHubError("GitHub token is empty or contains invalid characters")
        self._config = config
        self._sleep = sleep
        self._clock = clock
        # REST and GraphQL have separate quotas, so each is paused on its own.
        self._paused_until: dict[bool, float] = {}
        self._http = httpx.Client(
            base_url=config.base_url,
            timeout=config.timeout_seconds,
            transport=transport,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": f"Bearer {token}",
                "X-GitHub-Api-Version": config.api_version,
            },
        )

    @classmethod
    def from_env(cls, config: GitHubConfig) -> "GitHubClient":
        """Create a client with the token in `GITHUB_TOKEN`."""
        return cls(config, os.environ.get("GITHUB_TOKEN", ""))

    def get(
        self, path: str, params: Mapping[str, str | int] | None = None, etag: str | None = None
    ) -> GitHubResponse:
        """Fetch one URL. Pass the `etag` of an earlier response to skip unchanged data."""
        headers = {"If-None-Match": etag} if etag else None
        response = self._send(self._http.build_request("GET", path, params=params, headers=headers))
        if response.status_code == httpx.codes.NOT_MODIFIED:
            return GitHubResponse(data=None, etag=etag, modified=False)
        return GitHubResponse(response.json(), response.headers.get("ETag"), modified=True)

    def get_all_pages(self, path: str, params: Mapping[str, str | int] | None = None) -> list[Any]:
        """Fetch every page and return their bodies in order.

        If any page fails, this raises GitHubError and returns nothing.
        """
        request = self._http.build_request("GET", path, params=params)
        pages = []
        while True:
            response = self._send(request)
            pages.append(response.json())
            next_link = response.links.get("next")
            if next_link is None:
                return pages
            request = self._http.build_request("GET", next_link["url"])

    def graphql(self, query: str, variables: Mapping[str, Any]) -> Any:
        """Run a read-only GraphQL query and return its data.

        Objects that GitHub doesn't have are None in the data. Any other error raises GitHubError,
        because GitHub then sends incomplete data with status 200.
        """
        body = {"query": query, "variables": variables}
        answer = self._send(self._http.build_request("POST", _GRAPHQL_PATH, json=body)).json()
        errors = [e for e in answer.get("errors", []) if e.get("type") != "NOT_FOUND"]
        if errors or answer.get("data") is None:
            raise GitHubError(f"GraphQL query failed: {errors or answer.get('errors')}")
        return answer["data"]

    def _send(self, request: httpx.Request) -> httpx.Response:
        """Send a request, waiting and retrying by the rules in ADR 0013."""
        self._check_host(request.url)
        problem = ""
        for attempt in range(1, self._config.max_attempts + 1):
            self._wait_for_quota(request)
            try:
                response = self._http.send(request)
            except httpx.TransportError as error:
                problem = type(error).__name__
                wait = self._backoff(attempt)
            else:
                self._track_quota(response)
                ok = response.status_code == httpx.codes.OK
                broken = ok and not _is_json(response)
                if ok and not broken and not _is_rate_limited(response):
                    return response
                if response.status_code == httpx.codes.NOT_MODIFIED:
                    if "If-None-Match" in request.headers:
                        return response
                problem = f"HTTP {response.status_code}: {_message(response)}"
                if broken:
                    problem = "HTTP 200 without valid JSON"
                    wait = self._backoff(attempt)
                elif _is_rate_limited(response):
                    wait = self._rate_limit_wait(response, attempt)
                elif response.is_server_error:
                    wait = self._backoff(attempt)
                else:
                    raise GitHubError(
                        f"{request.method} {request.url} failed: {problem}", response.status_code
                    )
            if attempt < self._config.max_attempts:
                logger.warning(
                    "%s %s failed (%s), attempt %d of %d, waiting %.0fs",
                    request.method,
                    request.url,
                    problem,
                    attempt,
                    self._config.max_attempts,
                    wait,
                )
                self._sleep(wait)
        raise GitHubError(
            f"{request.method} {request.url} failed after {self._config.max_attempts} attempts: "
            f"{problem}"
        )

    def _check_host(self, url: httpx.URL) -> None:
        """Refuse to send the token anywhere but the configured API."""
        base = self._http.base_url
        if (url.scheme, url.host, url.port) != (base.scheme, base.host, base.port):
            raise GitHubError(f"Refusing to send the token to {url.scheme}://{url.host}")

    def _track_quota(self, response: httpx.Response) -> None:
        """Remember to pause if this response shows the quota has reached the reserve."""
        remaining = response.headers.get("X-RateLimit-Remaining")
        if remaining is None:
            return
        quota = _is_graphql(response.request)
        if int(remaining) <= self._config.quota_reserve:
            self._paused_until[quota] = self._clock() + _seconds_until_reset(response)
        else:
            self._paused_until.pop(quota, None)

    def _wait_for_quota(self, request: httpx.Request) -> None:
        paused_until = self._paused_until.pop(_is_graphql(request), None)
        if paused_until is None:
            return
        wait = paused_until - self._clock()
        if wait > 0:
            logger.info("GitHub quota is at the reserve, waiting %.0fs for the reset", wait)
            self._sleep(wait)

    def _backoff(self, attempt: int) -> float:
        """Exponential backoff with jitter."""
        base = self._config.backoff_base_seconds
        delay = min(base * 2 ** (attempt - 1), self._config.backoff_max_seconds)
        return delay + random.uniform(0, base)

    def _rate_limit_wait(self, response: httpx.Response, attempt: int) -> float:
        retry_after = response.headers.get("Retry-After")
        if retry_after is not None:
            return float(retry_after)
        if response.headers.get("X-RateLimit-Remaining") == "0":
            return _seconds_until_reset(response)
        return float(self._config.rate_limit_wait_seconds * 2 ** (attempt - 1))


def _is_graphql(request: httpx.Request) -> bool:
    return request.url.path == _GRAPHQL_PATH


def _is_json(response: httpx.Response) -> bool:
    try:
        response.json()
    except ValueError:
        return False
    return True


def _is_rate_limited(response: httpx.Response) -> bool:
    """Tell a rate limit from a plain 403, which means the token lacks permission."""
    if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
        return True
    if response.status_code == httpx.codes.OK:
        # GraphQL reports an exhausted quota with status 200.
        return _is_graphql(response.request) and any(
            error.get("type") == "RATE_LIMITED" for error in response.json().get("errors", [])
        )
    return response.status_code == httpx.codes.FORBIDDEN and (
        "Retry-After" in response.headers
        or response.headers.get("X-RateLimit-Remaining") == "0"
        or "rate limit" in _message(response).lower()
    )


def _seconds_until_reset(response: httpx.Response) -> float:
    """Time until the quota resets, by GitHub's clock because the local one may be off."""
    now = parsedate_to_datetime(response.headers["Date"]).timestamp()
    reset = int(response.headers["X-RateLimit-Reset"])
    return max(reset - now, 0) + _RESET_MARGIN_SECONDS


def _message(response: httpx.Response) -> str:
    """GitHub's error message, or the reason phrase if the body isn't its usual JSON."""
    try:
        return str(response.json()["message"])
    except (ValueError, KeyError, TypeError):
        return response.reason_phrase
