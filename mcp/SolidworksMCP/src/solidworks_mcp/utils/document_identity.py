"""Compare an expected identity with an open SolidWorks document."""

import ntpath
from pathlib import PurePosixPath, PureWindowsPath


def matches_document(expected: str, path: str | None, title: str | None) -> bool:
    full_path = PureWindowsPath(expected).is_absolute() or PurePosixPath(expected).is_absolute()
    if path:
        return full_path and ntpath.normcase(ntpath.normpath(path)) == ntpath.normcase(ntpath.normpath(expected))
    return bool(title and not full_path and title.casefold() == expected.casefold())
