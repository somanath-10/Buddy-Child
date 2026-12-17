"""Generate per-stack disposable credentials outside the source tree."""

import argparse
import os
import secrets
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def create(path: Path) -> None:
    path = path.resolve()
    if path.is_relative_to(ROOT):
        raise ValueError("the Compose credential file must be outside the source tree")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent) as temp:
        temp.write(f"BUDDY_LOCAL_POSTGRES_PASSWORD={secrets.token_hex(32)}\n")
        temp.write(f"BUDDY_LOCAL_GATEWAY_PASSWORD={secrets.token_hex(32)}\n")
        temp.flush()
        try:
            os.link(temp.name, path)
        except FileExistsError:
            if path.stat().st_mode & 0o077:
                raise PermissionError(
                    "existing local credential file is accessible to other users"
                ) from None


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    create(parser.parse_args().path)
