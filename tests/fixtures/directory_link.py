"""Directory aliases for tests that exercise resolved path identity."""

import os
from pathlib import Path


def link_directory(link: Path, target: Path) -> None:
    if os.name == "nt":
        # A junction needs no Developer Mode or elevated symlink privilege.
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def unlink_directory(link: Path) -> None:
    if os.name == "nt":
        link.rmdir()
    else:
        link.unlink()
