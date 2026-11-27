"""HTTP client of the LegacyLens runner API (standard library only)."""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import IO, Any

#: Header the backend authenticates the runner with.
TOKEN_HEADER = "X-Runner-Token"
#: Path of the runner API under the backend's base URL.
API_PREFIX = "/api/v1/runner"


class RunnerClientError(Exception):
    """The backend refused a request or could not be reached."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class RunnerRedirectRefused(RunnerClientError):
    """The backend redirected somewhere the client will not follow: a
    configuration error (a wrong base URL), not an outage, so ``serve``
    stops on it instead of retrying."""


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin(url: str) -> tuple[str, str, int | None]:
    """Scheme, host and port of *url*; ValueError on a malformed port."""
    parts = urllib.parse.urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port or _DEFAULT_PORTS.get(scheme)
    return scheme, (parts.hostname or "").lower(), port


def _same_backend(
    base: tuple[str, str, int | None], new: tuple[str, str, int | None]
) -> bool:
    """*new* is the backend: the same origin, or the same host upgraded from
    http to https (on the same port, or from the default port to the
    default port). A downgrade to http is never followed."""
    if new == base:
        return True
    (scheme, host, port), (new_scheme, new_host, new_port) = base, new
    if host != new_host or (scheme, new_scheme) != ("http", "https"):
        return False
    return new_port == port or (port, new_port) == (80, 443)


class _BackendRedirectsOnly(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only within the backend (:func:`_same_backend`),
    and never of a POST. urllib copies every header, the token too, onto
    the redirected request, so a redirect anywhere else would hand the
    token to that server; and it replays a redirected POST as a GET with
    no body, so a result could look accepted without arriving."""

    def __init__(self, base_url: str) -> None:
        self.origin = _origin(base_url)

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        try:
            new_origin = _origin(newurl)
        except ValueError:
            new_origin = None
        if new_origin is None or not _same_backend(self.origin, new_origin):
            fp.close()
            raise RunnerRedirectRefused(
                f"refusing a redirect outside the backend: {newurl}", status=code
            )
        if req.get_method() == "POST":
            fp.close()
            raise RunnerRedirectRefused(
                f"refusing to follow a redirect of a POST (its body would be "
                f"dropped): {newurl}; point the runner at the final URL",
                status=code,
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class RunnerClient:
    """Claims jobs, downloads packs and reports results."""

    def __init__(self, base_url: str, token: str, timeout: float = 60.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(_BackendRedirectsOnly(self.base_url))

    def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> tuple[int, bytes]:
        if not path.startswith("/"):
            # The token goes with every request: never follow a URL the
            # backend hands back to another host.
            raise RunnerClientError(f"refusing a request outside the backend: {path}")
        url = f"{self.base_url}{path}"
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header(TOKEN_HEADER, self.token)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            with exc:
                body = exc.read().decode("utf-8", "replace")[:500]
            raise RunnerClientError(
                f"{method} {url}: HTTP {exc.code} {body}", status=exc.code
            ) from exc
        except (urllib.error.URLError, OSError) as exc:
            raise RunnerClientError(f"{method} {url}: {exc}") from exc

    def claim(self, runner_name: str) -> dict[str, Any] | None:
        """The next queued job (now running for this runner), or None."""
        status, body = self._request(
            "POST", f"{API_PREFIX}/jobs/claim", {"runner": runner_name}
        )
        if status == 204 or not body.strip():
            return None
        job = _json(body, "claim")
        if not isinstance(job, dict) or not job.get("id"):
            raise RunnerClientError(
                f"claim answered something that is not a job: {body[:200]!r}"
            )
        return job

    def download_pack(self, job: dict[str, Any]) -> bytes:
        """The zip of ``job``."""
        path = str(job.get("pack_url") or f"{API_PREFIX}/jobs/{job['id']}/pack")
        _, body = self._request("GET", path)
        return body

    def report(self, job_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Post the outcome of ``job_id``; the backend's job summary."""
        _, body = self._request("POST", f"{API_PREFIX}/jobs/{job_id}/result", payload)
        result = _json(body, "report") if body.strip() else {}
        return result if isinstance(result, dict) else {}


def _json(body: bytes, what: str) -> Any:
    """`body` as JSON. A body that is not (a proxy's HTML page answered
    with 200) is a RunnerClientError, which `serve` retries: as a bare
    ValueError it stopped the runner (2026-11-05)."""
    try:
        return json.loads(body)
    except ValueError as exc:
        raise RunnerClientError(
            f"{what} answered something that is not JSON: {body[:200]!r}"
        ) from exc
