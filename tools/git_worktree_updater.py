"""Fast-forward Git installs without overlaying source archives or losing local files."""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import stat
import subprocess
import tempfile


def is_git_install(root: Path) -> bool:
    marker = root / ".git"
    return marker.exists() or marker.is_symlink()


def _git(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), "-c", "submodule.recurse=false", *args],
        check=check, stdout=subprocess.PIPE,
    )


def _read(root: Path, *args: str) -> str:
    return os.fsdecode(_git(root, *args).stdout).rstrip("\r\n")


def _check_clean(root: Path) -> None:
    if _git(root, "status", "--porcelain=v1", "--untracked-files=no", "--ignore-submodules=none").stdout:
        raise ValueError("Lokale Änderungen an versionierten Dateien zuerst sichern oder committen.")


def _paths(root: Path, old: str, new: str, *args: str) -> list[PurePosixPath]:
    raw = _git(root, "diff", "--name-only", "--no-renames", *args, "-z", old, new, "--").stdout
    return [PurePosixPath(os.fsdecode(path)) for path in raw.split(b"\0") if path]


def _regular_collisions(root: Path, additions: list[PurePosixPath]) -> list[PurePosixPath]:
    collisions = []
    for relative in additions:
        path = root
        for index, name in enumerate(relative.parts):
            path = path / name
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                break
            if index < len(relative.parts) - 1 and stat.S_ISDIR(mode):
                continue
            if index == len(relative.parts) - 1 and stat.S_ISREG(mode):
                collisions.append(relative)
                break
            raise ValueError(
                f"Git-Update abgebrochen: Dateitypkonflikt bei {str(path.relative_to(root))!r}. "
                "Keine Datei wurde automatisch verschoben."
            )
    return collisions


def _tracking_refs(root: Path) -> tuple[str, str]:
    branch = os.fsdecode(_git(root, "symbolic-ref", "--quiet", "HEAD", check=False).stdout).rstrip("\r\n")
    if not branch:
        raise ValueError("Git-Update benötigt einen ausgecheckten Branch mit Upstream.")
    upstream = _read(root, "rev-parse", "--symbolic-full-name", "--verify", "@{upstream}")
    if not upstream.startswith("refs/"):
        raise ValueError("Der Upstream des aktuellen Branches ist nicht eindeutig.")
    return branch, upstream


def _check_update_context(root: Path, refs: tuple[str, str], commit: str) -> None:
    try:
        unchanged = _tracking_refs(root) == refs and _read(root, "rev-parse", "--verify", "HEAD^{commit}") == commit
    except (OSError, ValueError, subprocess.SubprocessError):
        unchanged = False
    if not unchanged:
        raise ValueError("Git-Branch, Upstream oder Commit wurde zwischenzeitlich geändert. Bitte erneut versuchen.")


def update_git(root: Path, protected_names: set[str]) -> str:
    if Path(_read(root, "rev-parse", "--show-toplevel")).resolve() != root.resolve():
        raise ValueError("Der angegebene Ordner ist nicht das Git-Arbeitsverzeichnis.")
    refs = _tracking_refs(root)
    _check_clean(root)
    old = _read(root, "rev-parse", "--verify", "HEAD^{commit}")
    _check_update_context(root, refs, old)
    _git(root, "fetch", "--no-tags", "--no-recurse-submodules")
    _check_update_context(root, refs, old)
    new = _read(root, "rev-parse", "--verify", refs[1] + "^{commit}")
    if old == new:
        return new
    if _git(root, "merge-base", "--is-ancestor", old, new, check=False).returncode:
        raise ValueError("Lokaler Branch und Upstream sind nicht per Fast-Forward aktualisierbar.")
    _check_clean(root)
    protected = {name.casefold() for name in protected_names}
    for path in _paths(root, old, new):
        if (not path.parts or path.is_absolute() or ".." in path.parts
                or any("\\" in name or ":" in name for name in path.parts)
                or path.parts[0].casefold() in protected or path.parts[0].casefold().startswith(".simpleoffice-")):
            raise ValueError(f"Git-Update würde einen geschützten Pfad ändern: {str(path)!r}.")
    collisions = _regular_collisions(root, _paths(root, old, new, "--diff-filter=A"))
    _check_update_context(root, refs, old)
    backup = None
    moved: list[tuple[Path, Path]] = []
    if collisions:
        # A private sibling directory keeps these files out of the index and
        # makes recovery possible even if the repository cannot be updated.
        backup = Path(tempfile.mkdtemp(prefix=f"{root.name}-update-backup-", dir=root.parent))
        print(f"Sicherung für {len(collisions)} lokale Konfliktdatei(en): {backup}", flush=True)
    try:
        for relative in collisions:
            original = root / relative
            assert backup is not None
            saved = backup / relative
            saved.parent.mkdir(parents=True, exist_ok=True)
            original.rename(saved)
            moved.append((original, saved))
        _check_update_context(root, refs, old)
        _git(root, "merge", "--ff-only", "--no-overwrite-ignore", "--no-autostash", new)
    except (OSError, ValueError, subprocess.SubprocessError):
        # Do not overwrite any file that appeared after the move. A remaining
        # original is still available at the backup path printed above.
        try:
            _check_update_context(root, refs, old)
        except ValueError:
            pass  # The private backup remains intact for the original branch.
        else:
            for original, saved in reversed(moved):
                if not os.path.lexists(original):
                    saved.rename(original)
        raise
    return new
