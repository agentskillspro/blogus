"""HTTP client for api.agentskillspro.com.

Safety properties (shared with pruf and serum):
  * https only, except to localhost; never follows redirects
  * the bearer token is only attached by this client, to its own base URL
  * idempotent GETs retry on connection errors and 502/503/504 (the API
    scales to zero); POSTs never retry
  * every failure is an ApiError whose `next` says what to do
"""

import platform
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from blogus import __version__
from blogus.infrastructure.asp import config
from blogus.shared.exceptions import ApiError, NotSignedIn

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
RETRY_STATUS = {502, 503, 504}


def user_agent() -> str:
    return f"blogus/{__version__} ({platform.system().lower()}-{platform.machine().lower()})"


def check_transport(base: str) -> None:
    parts = urlsplit(base)
    if parts.username or parts.password:
        raise ApiError(
            "ASP_API_URL must not contain credentials; use ASP_API_KEY for the token",
            next=["set ASP_API_URL to https://host without user:password@"],
            code="insecure_endpoint",
        )
    if parts.scheme == "https":
        return
    if parts.scheme == "http" and (parts.hostname or "") in LOCAL_HOSTS:
        return
    raise ApiError(
        f"refusing to send credentials to {base}: use https (plain http is only allowed to localhost)",
        next=["set ASP_API_URL to an https:// URL"],
        code="insecure_endpoint",
    )


def _message(resp: httpx.Response) -> str:
    try:
        body = resp.json()
    except ValueError:
        return resp.text[:200].strip()
    if isinstance(body, dict):
        for key in ("message", "error", "detail"):
            if isinstance(body.get(key), str):
                return body[key]
    return ""


@dataclass
class DeviceStart:
    device_code: str
    user_code: str
    verification_uri: str
    interval: int = 5
    expires_in: int = 600


class AspClient:
    def __init__(
        self, base: str | None = None, token: str | None = None, transport=None, sleep=time.sleep
    ):
        self.base = (base or config.api_url()).rstrip("/")
        check_transport(self.base)
        self.token = token
        self._sleep = sleep
        self._http = httpx.Client(
            base_url=self.base,
            headers={"User-Agent": user_agent(), "Accept": "application/json"},
            timeout=httpx.Timeout(60.0, connect=10.0),
            follow_redirects=False,
            transport=transport,
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _headers(self, extra: dict | None = None) -> dict:
        headers = dict(extra or {})
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    def request(
        self, method: str, path: str, *, json=None, params=None, headers=None, ok=(200, 201)
    ) -> httpx.Response:
        # Only ever this client's own base URL: the token never goes anywhere else.
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("AspClient only requests paths on its own base URL")
        attempts = 4 if method == "GET" else 1
        for attempt in range(attempts):
            try:
                resp = self._http.request(
                    method, path, json=json, params=params, headers=self._headers(headers)
                )
            except httpx.TransportError as e:
                if attempt + 1 < attempts:
                    self._sleep(0.5 * 2**attempt)
                    continue
                raise ApiError(
                    f"cannot reach {self.base}{path} ({type(e).__name__})",
                    next=["check your network, or ASP_API_URL"],
                    code="network",
                ) from None
            if resp.status_code in RETRY_STATUS and attempt + 1 < attempts:
                self._sleep(0.5 * 2**attempt)
                continue
            if resp.status_code in ok:
                return resp
            raise self._error(resp, path)
        raise AssertionError("unreachable")

    def _error(self, resp: httpx.Response, path: str) -> ApiError:
        status, msg = resp.status_code, _message(resp)
        if self.token:
            msg = msg.replace(self.token, "***")  # never echo a credential the server reflected
        detail = f": {msg}" if msg else ""
        if 300 <= status < 400:
            return ApiError(
                f"{self.base} answered {path} with a redirect; blogus does not follow redirects",
                next=["check ASP_API_URL"],
                code="redirect",
            )
        if status == 401:
            return NotSignedIn(
                f"not signed in to {self.base}{detail}", next=["blogus login", "or set ASP_API_KEY"]
            )
        if status == 402:
            return ApiError(
                f"this needs a paid plan{detail}",
                next=["https://www.agentskillspro.com/pricing/"],
                code="payment_required",
            )
        if status == 403:
            return ApiError(f"not allowed{detail}", next=["blogus whoami"], code="forbidden")
        if status == 404:
            return ApiError(
                f"not found: {path}{detail}",
                next=["blogus push", "check ASP_API_URL"],
                code="not_found",
            )
        if status == 409:
            return ApiError(f"conflict{detail}", next=["retry the command"], code="conflict")
        if status in (400, 413, 422):
            return ApiError(
                f"the server rejected the request{detail}", next=["blogus verify"], code="rejected"
            )
        if status == 429:
            return ApiError(f"rate limited{detail}", next=["wait and retry"], code="rate_limited")
        if status == 501:
            return ApiError(
                f"{self.base} does not support this yet{detail}",
                next=["uv tool upgrade blogus", "check ASP_API_URL"],
                code="unsupported",
            )
        return ApiError(
            f"{self.base} returned HTTP {status}{detail}", next=["retry later"], code="server"
        )

    # ---------------------------------------------------------------- calls

    def capabilities(self) -> list[str]:
        body = self.request("GET", "/v1/capabilities").json()
        caps = body.get("capabilities") if isinstance(body, dict) else None
        return [c for c in caps if isinstance(c, str)] if isinstance(caps, list) else []

    def require(self, capability: str) -> None:
        if capability not in self.capabilities():
            raise ApiError(
                f"{self.base} does not offer `{capability}` yet",
                next=["uv tool upgrade blogus", "check ASP_API_URL"],
                code="unsupported",
            )

    def session(self) -> dict:
        body = self.request("GET", "/v1/auth/session").json()
        return body if isinstance(body, dict) else {}

    def device_start(self) -> DeviceStart:
        body = self.request("POST", "/v1/auth/device/start", json={"client": "blogus"}).json()
        try:
            return DeviceStart(
                device_code=body["device_code"],
                user_code=body["user_code"],
                verification_uri=body.get("verification_uri_complete") or body["verification_uri"],
                interval=int(body.get("interval") or 5),
                expires_in=int(body.get("expires_in") or 600),
            )
        except (KeyError, TypeError, ValueError):
            raise ApiError(
                "unexpected response from /v1/auth/device/start", code="bad_response"
            ) from None

    def device_poll(self, device_code: str) -> tuple[str, dict]:
        """("granted", body) | ("pending", {}) | ("slow_down", {}) | ("denied", {}) | ("expired", {})."""
        try:
            resp = self._http.post(
                "/v1/auth/device/poll",
                json={"device_code": device_code},
                headers={"User-Agent": user_agent()},
            )
        except httpx.TransportError:
            return "pending", {}  # keep polling until the code expires
        if resp.status_code == 200:
            return "granted", resp.json()
        return {428: "pending", 429: "slow_down", 403: "denied", 410: "expired"}.get(
            resp.status_code, "error"
        ), {}

    def push_lock(self, payload: dict, idempotency_key: str) -> dict:
        resp = self.request(
            "POST",
            "/v1/blogus/locks",
            json=payload,
            headers={"Idempotency-Key": idempotency_key},
            ok=(200, 201),
        )
        return resp.json()

    def latest_lock(self, remote: str, branch: str | None) -> dict:
        params = {"remote": remote}
        if branch:
            params["branch"] = branch
        return self.request("GET", "/v1/blogus/locks/latest", params=params).json()
