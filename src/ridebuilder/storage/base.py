"""Persistence and cache ports."""

from typing import Protocol


class CacheStore(Protocol):
    def get_cache(self, namespace: str, key: str) -> object | None: ...

    def set_cache(
        self, namespace: str, key: str, value: object, *, ttl_seconds: float
    ) -> None: ...
