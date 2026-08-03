"""Atomic file-writing helpers for exporters."""

from __future__ import annotations

import os
import tempfile
from contextlib import suppress
from pathlib import Path

from ridebuilder.exporters.errors import ExportError


def atomic_write_text(destination: Path, content: str, *, format_name: str) -> Path:
    temporary_name: str | None = None
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            prefix=f".{destination.name}.",
            dir=destination.parent,
            delete=False,
        ) as temporary:
            temporary_name = temporary.name
            temporary.write(content)
        os.replace(temporary_name, destination)
    except OSError as exc:
        if temporary_name is not None:
            with suppress(OSError):
                Path(temporary_name).unlink(missing_ok=True)
        raise ExportError(f"could not write {format_name} file '{destination}': {exc}") from exc
    return destination
