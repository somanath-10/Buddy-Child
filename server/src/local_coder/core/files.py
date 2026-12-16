import difflib
import hashlib
import json
import os
import shutil
from pathlib import Path

from .constants import DEPENDENCIES, SKIP


def dump(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def ignored(name):
    return name in SKIP or (name.startswith(".env") and name not in {".env.example", ".env.sample"})


def walk_files(root):
    for current, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not ignored(d) and not (Path(current) / d).is_symlink())
        for name in sorted(files):
            p = Path(current) / name
            if not ignored(name) and not p.is_symlink():
                yield p


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def manifest(root):
    return {str(p.relative_to(root)): digest(p) for p in walk_files(root)}


def snapshot(source, destination, max_mb):
    """Copy sources, preserving dirty/untracked files; omit secrets and dependencies."""
    total = sum(p.stat().st_size for p in walk_files(source))
    if total > max_mb * 1024 * 1024:
        raise ValueError(
            f"Project snapshot is {total / 1024 / 1024:.0f} MiB; increase --max-copy-mb {max_mb}."
        )
    links = []

    def ignore(current, names):
        for name in names:
            p = Path(current) / name
            if name in DEPENDENCIES and p.is_dir():
                links.append((p, destination / p.relative_to(source)))
        return [name for name in names if ignored(name) or (Path(current) / name).is_symlink()]

    shutil.copytree(source, destination, ignore=ignore)
    for original, target in links:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.symlink_to(original.resolve(), target_is_directory=True)


def changes(run):
    before, after = manifest(run / "baseline"), manifest(run / "workspace")
    rows = []
    patch = []
    for name in sorted(before.keys() | after.keys()):
        if before.get(name) == after.get(name):
            continue
        rows.append({"path": name, "before": before.get(name), "after": after.get(name)})
        old = run / "baseline" / name
        new = run / "workspace" / name
        try:
            a = old.read_text().splitlines(keepends=True) if old.exists() else []
            b = new.read_text().splitlines(keepends=True) if new.exists() else []
            patch.extend(difflib.unified_diff(a, b, fromfile="a/" + name, tofile="b/" + name))
        except UnicodeError:
            patch.append(f"Binary file changed: {name}\n")
    dump(run / "changes.json", rows)
    (run / "changes.patch").write_text("".join(patch))
    return rows
