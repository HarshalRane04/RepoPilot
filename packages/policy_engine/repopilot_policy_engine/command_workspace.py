"""Give each allowed check a private scratch copy, including its HOME and cache."""

import os
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def _excluded(directory: str, names: list[str]) -> set[str]:
    ignored = {".git", ".repopilot"}.intersection(names)
    for name in names:
        if name in ignored:
            continue
        entry = Path(directory, name)
        if entry.is_symlink() or not (entry.is_file() or entry.is_dir()):
            raise ValueError("A check requires regular source files without links.")
    return ignored


@contextmanager
def command_workspace(source: Path, directory: Path, *, command: str = "") -> Iterator[tuple[Path, dict[str, str]]]:
    """Never execute a suite in the directory used for review or publication.

    This prevents a tool writing cache or generating fixtures from changing
    another check's input. It is not a substitute for process isolation.
    """
    relative = directory.relative_to(source)
    if ".." in relative.parts:
        raise ValueError("Check directory must be within its source copy.")
    with tempfile.TemporaryDirectory(prefix="repopilot-check-") as scratch:
        home = Path(scratch, "home")
        home.mkdir(mode=0o700)
        tmp = Path(scratch, "tmp")
        tmp.mkdir(mode=0o700)
        checkout = Path(scratch).resolve() / "source"
        # Do not follow links even if a file changes while the copy is made.
        try:
            shutil.copytree(source, checkout, symlinks=True, ignore=_excluded)
        except OSError as exc:
            raise ValueError("Could not copy the run for validation. Check source size and runner disk space.") from exc
        cwd = checkout / relative
        if not cwd.is_dir() or cwd.resolve() != cwd:
            raise ValueError("Check directory missing from the source copy.")
        env = {"HOME": os.fspath(home), "TMPDIR": os.fspath(tmp), "XDG_CACHE_HOME": os.fspath(home / ".cache")}
        # Always test the submitted code. A src-layout package is otherwise
        # missing or silently shadowed by a copy installed in the runner image.
        parts = command.split()
        if parts[:1] == ["pytest"] or parts[:3] in (["python", "-m", "pytest"], ["python3", "-m", "pytest"]):
            src = cwd / "src"
            if src.is_dir() and src.resolve() == src:
                if os.pathsep in os.fspath(src):
                    raise ValueError("The check directory contains a Python path separator.")
                env["PYTHONPATH"] = os.fspath(src)
        yield cwd, env
