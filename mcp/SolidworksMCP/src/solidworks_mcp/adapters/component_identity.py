"""Resolve exact component identities from a live assembly inventory."""

from __future__ import annotations

import ntpath
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


def is_full_path(path: str) -> bool:
    return PureWindowsPath(path).is_absolute() or PurePosixPath(path).is_absolute()


def path_key(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path))


class ComponentReference(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    file_path: str = Field(description="Complete referenced part or assembly path")
    name: str | None = Field(default=None, min_length=1, description="Exact live instance name if the file is instanced more than once")

    @field_validator("file_path")
    @classmethod
    def require_full_path(cls, value: str) -> str:
        if not is_full_path(value):
            raise ValueError("file_path must be a complete referenced file path")
        return value


def resolve_component(reference: str | ComponentReference, rows: list[tuple[str, str, Any]], assembly: str):
    if isinstance(reference, ComponentReference):
        name, path = reference.name, reference.file_path
    elif is_full_path(reference):
        name, path = None, reference
    else:
        name, path = reference, None
    candidates = [(actual_name, actual_path, component) for actual_name, actual_path, component in rows
                  if (name is None or name.casefold() == actual_name.casefold())
                  and (path is None or (actual_path and path_key(path) == path_key(actual_path)))]
    unreadable = [row for row in rows if not row[0] or (path and name is None and not row[1])]
    if len(candidates) == 1 and not unreadable and candidates[0][1] and is_full_path(candidates[0][1]):
        return candidates[0]
    target = ", ".join(filter(None, (name, path))) or "(empty)"
    related = candidates or [row for row in rows if (name and name.casefold() == row[0].casefold())
                             or (path and row[1] and path_key(path) == path_key(row[1]))] or rows
    details = "; ".join(f"{n} -> {p or '(path unavailable)'}" for n, p, _ in related[:12]) or "none"
    if len(related) > 12:
        details += f"; {len(related) - 12} more (see list_components)"
    incomplete = f" {len(unreadable)} instance(s) lack a readable identity." if unreadable else ""
    raise ValueError(f"Assembly {assembly!r}: {len(candidates)} exact match(es) for {target!r}; "
                     f"a single instance with a verified full path is required.{incomplete} Instances: {details}.")
