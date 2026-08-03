"""Shared errors and HTTP response handling for external providers."""

from __future__ import annotations

import re
from typing import Any

import httpx


class ProviderError(RuntimeError):
    """Base class for a safe, provider-labelled integration failure."""

    def __init__(self, provider: str, message: str, *, status_code: int | None = None) -> None:
        self.provider = provider
        self.message = message
        self.status_code = status_code
        super().__init__(f"{provider}: {message}")


class ProviderAuthenticationError(ProviderError):
    """The provider rejected its configured credentials."""


class ProviderRateLimitError(ProviderError):
    """The provider rejected a request because its quota was exhausted."""

    def __init__(
        self,
        provider: str,
        message: str,
        *,
        retry_after: str | None = None,
        status_code: int = 429,
    ) -> None:
        self.retry_after = retry_after
        super().__init__(provider, message, status_code=status_code)


class ProviderRequestError(ProviderError):
    """The provider rejected a malformed or unsupported request."""


class ProviderResponseError(ProviderError):
    """The provider returned a response that did not match its contract."""


class ProviderUnavailableError(ProviderError):
    """The provider timed out, could not be reached, or failed server-side."""


class NoRouteError(ProviderError):
    """The provider could not find a route between valid locations."""


class UnsupportedCapabilityError(ProviderError):
    """The configured adapter cannot provide the requested capability."""


async def request_json(
    client: httpx.AsyncClient,
    provider: str,
    method: str,
    url: str,
    **kwargs: Any,
) -> Any:
    """Make an HTTP request and translate transport/status/JSON failures."""

    try:
        response = await client.request(method, url, **kwargs)
    except (httpx.TimeoutException, httpx.NetworkError) as exc:
        raise ProviderUnavailableError(provider, "request failed or timed out") from exc
    except httpx.RequestError as exc:
        raise ProviderUnavailableError(provider, "request could not be completed") from exc

    if response.status_code >= 400:
        message = _redact(_error_message(response), kwargs)
        if response.status_code in {401, 403}:
            raise ProviderAuthenticationError(
                provider, message or "authentication failed", status_code=response.status_code
            )
        if response.status_code == 429:
            raise ProviderRateLimitError(
                provider,
                message or "rate limit exceeded",
                retry_after=response.headers.get("Retry-After"),
            )
        if response.status_code >= 500:
            raise ProviderUnavailableError(
                provider, message or "service is unavailable", status_code=response.status_code
            )
        raise ProviderRequestError(
            provider, message or "request was rejected", status_code=response.status_code
        )

    try:
        payload = response.json()
    except ValueError as exc:
        raise ProviderResponseError(provider, "response was not valid JSON") from exc
    return payload


def _error_message(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    value: object = payload.get("message") or payload.get("error")
    if isinstance(value, dict):
        value = value.get("message")
    if not isinstance(value, str):
        return ""
    return value.strip()[:500]


def _redact(message: str, request_options: dict[str, Any]) -> str:
    if not message:
        return message
    secrets: list[str] = []
    params = request_options.get("params")
    if isinstance(params, dict):
        secrets.extend(
            str(value)
            for key, value in params.items()
            if str(key).lower() in {"api_key", "apikey", "key", "token", "access_token"} and value
        )
    headers = request_options.get("headers")
    if isinstance(headers, dict):
        secrets.extend(
            str(value)
            for key, value in headers.items()
            if str(key).lower() in {"authorization", "proxy-authorization", "x-api-key"} and value
        )
    for secret in secrets:
        message = message.replace(secret, "[redacted]")
    return re.sub(
        r"(?i)(api[_-]?key|access[_-]?token|token|authorization)=([^&\s]+)",
        r"\1=[redacted]",
        message,
    )
