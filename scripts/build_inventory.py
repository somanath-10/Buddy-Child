"""Collect a bounded CycloneDX inventory from already-built synthetic local images."""

import argparse
import asyncio
import hashlib
import json
import re
import subprocess
from pathlib import Path
from typing import Any
from uuid import uuid4

from run_gates import (
    RELEASE_FAMILIES,
    SUPPORT_FAMILIES,
    require_local_engine,
    source_sha256,
)

from fixture_launcher import DockerSandbox, SandboxError

_ID = re.compile(r"sha256:[0-9a-f]{64}")
_FAMILY = {
    "foundation": "infrastructure/compose/Dockerfile",
    "learner": "infrastructure/compose/Dockerfile.learner",
    "edge": "infrastructure/proxy/Dockerfile",
    "sandbox": "infrastructure/sandbox-images/Dockerfile",
    "database": "infrastructure/database/Dockerfile",
    "temporal": "infrastructure/temporal/Dockerfile",
}
# The database entrypoint prepares its data directory as root, then drops to postgres.
_USER = {"database": "", "temporal": "temporal"}
# apk names a group of packages with a leading dot, and the scanner lists it too.
_SAFE = re.compile(r"\.?[A-Za-z0-9][A-Za-z0-9._~+@:-]{0,150}")
_ROOT = Path(__file__).resolve().parents[1]
_OS_PACKAGES = """
if [ -x /usr/bin/dpkg-query ]; then
  dpkg-query -W -f='${binary:Package}\t${Version}\n'
elif [ -r /lib/apk/db/installed ]; then
  awk '/^P:/{name=substr($0,3)} /^V:/{print name "\t" substr($0,3)}' /lib/apk/db/installed
else
  exit 89
fi
"""
# The sandbox has no shell, so its own Python reads the same package database.
_SANDBOX_PACKAGES = """name = None
for line in open('/lib/apk/db/installed', encoding='utf-8'):
    if line.startswith('P:'):
        name = line[2:].strip()
    elif line.startswith('V:'):
        print(name, line[2:].strip(), sep='\\t')
"""
_PY_PACKAGES = """from importlib.metadata import distributions
for d in distributions():
    print(d.metadata['Name'], d.version, sep='\\t')
"""


def _docker(args: list[str]) -> str:
    result = subprocess.run(
        ["docker", *args], check=False, capture_output=True, text=True, timeout=90
    )
    if result.returncode or len(result.stdout) > 1_048_576:
        raise ValueError("local image inventory command failed")
    return result.stdout


def _inside(identifier: str, entry: str, *args: str) -> str:
    return _docker(
        [
            "run",
            "--rm",
            "--pull=never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--pids-limit",
            "64",
            "--memory",
            "128m",
            "--cpus",
            "1",
            "--user",
            "65532:65532",
            "--entrypoint",
            entry,
            identifier,
            *args,
        ]
    )


def _packages(raw: str, kind: str) -> list[dict[str, str]]:
    pairs: set[tuple[str, str]] = set()
    for line in raw.splitlines():
        name, sep, version = line.partition("\t")
        if not sep or not _SAFE.fullmatch(name) or not _SAFE.fullmatch(version):
            raise ValueError("unexpected runtime package metadata")
        pairs.add((name, version))
    if not pairs:
        raise ValueError("empty runtime package inventory")
    return [
        {"type": kind, "name": name, "version": version, "bom-ref": f"{kind}:{name}:{version}"}
        for name, version in sorted(pairs)
    ]


def _bases(family: str) -> list[str]:
    path = _ROOT / _FAMILY[family]
    bases = set()
    for line in path.read_text().splitlines():
        text = line.strip()
        if not text.upper().startswith("FROM "):
            continue
        image = text.split()[1]
        if image in ("build", "deps"):
            continue
        _, sep, digest = image.rpartition("@")
        if not sep or not _ID.fullmatch(digest):
            raise ValueError("unverified base image")
        bases.add(image)
    if not bases:
        raise ValueError("no immutable image input")
    return sorted(bases)


def inventory(family: str, identifier: str) -> dict[str, Any]:
    if family not in _FAMILY or not _ID.fullmatch(identifier):
        raise ValueError("expected a known fixture family and immutable local image ID")
    [image] = json.loads(_docker(["image", "inspect", identifier]))
    image_id = image["Id"]
    layers = image["RootFS"]["Layers"]
    descriptor = image.get("Descriptor") or {}
    digest = descriptor.get("digest")
    if digest is not None and not _ID.fullmatch(digest):
        raise ValueError("invalid OCI descriptor digest")
    if (
        image_id != identifier
        or image.get("Os") != "linux"
        or image.get("Architecture") not in ("arm64", "amd64")
        or not layers
        or not all(_ID.fullmatch(layer) for layer in layers)
        or image["Config"].get("User", "") != _USER.get(family, "65532:65532")
    ):
        raise ValueError("unexpected built image metadata")
    listing = (
        _inside(identifier, "/usr/local/bin/python", "-I", "-S", "-c", _SANDBOX_PACKAGES)
        if family == "sandbox"
        else _inside(identifier, "/bin/sh", "-ec", _OS_PACKAGES)
    )
    components = _packages(listing, "operating-system")
    if family in ("foundation", "learner"):
        components += _packages(
            _inside(identifier, "/app/.venv/bin/python", "-I", "-c", _PY_PACKAGES), "library"
        )
    return {
        "bomFormat": "CycloneDX",
        "specVersion": "1.6",
        "version": 1,
        "metadata": {
            "component": {"type": "container", "name": family, "version": image_id},
            "properties": [
                {"name": "buddy:scope", "value": "actual_synthetic_local_runtime_inventory"},
                {"name": "buddy:platform", "value": image["Os"] + "/" + image["Architecture"]},
                {"name": "buddy:local-image-id", "value": image_id},
                {
                    "name": "buddy:oci-descriptor-digest",
                    "value": digest or "NOT_REPORTED_BY_ENGINE",
                },
                *({"name": "buddy:pinned-base", "value": base} for base in _bases(family)),
                *({"name": "buddy:rootfs-diff-id", "value": layer} for layer in layers),
            ],
        },
        "components": components,
    }


def inventory_bytes(report: dict[str, Any]) -> bytes:
    return (json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n").encode()


def inventory_claim(family: str, identifier: str) -> tuple[bytes, dict[str, Any]]:
    report = inventory(family, identifier)
    data = inventory_bytes(report)
    digest = next(
        p["value"]
        for p in report["metadata"]["properties"]
        if p["name"] == "buddy:oci-descriptor-digest"
    )
    if not _ID.fullmatch(digest) or len(report["components"]) < 4:
        raise ValueError("engine did not provide complete runtime metadata")
    return data, {
        "local_id": identifier,
        "descriptor_digest": digest,
        "sbom_sha256": hashlib.sha256(data).hexdigest(),
        "components": len(report["components"]),
    }


def prepare(directory: Path) -> None:
    require_local_engine()
    directory.mkdir(mode=0o700, parents=True, exist_ok=False)
    sboms = directory / "inventories"
    sboms.mkdir(mode=0o700)
    source = source_sha256()
    prefix = f"buddy-p13-candidate-{uuid4().hex}"
    tagged = []
    claims = {}
    try:
        for family in (*RELEASE_FAMILIES, *SUPPORT_FAMILIES):
            tag = f"{prefix}-{family}:local"
            if family == "sandbox":
                identifier = "sha256:" + asyncio.run(DockerSandbox.build()).image_digest
                _docker(["image", "tag", identifier, tag])
            else:
                context = str(Path(_FAMILY[family]).parent) if family in SUPPORT_FAMILIES else "."
                result = subprocess.run(
                    [
                        "docker",
                        "build",
                        "--pull=false",
                        "--file",
                        _FAMILY[family],
                        "-t",
                        tag,
                        context,
                    ],
                    cwd=_ROOT,
                    check=False,
                    timeout=900,
                )
                if result.returncode:
                    raise ValueError(f"build failed for {family}")
                identifier = _docker(["image", "inspect", "--format", "{{.Id}}", tag]).strip()
            tagged.append(tag)
            data, claims[family] = inventory_claim(family, identifier)
            (sboms / f"{family}.cdx.json").write_bytes(data)
        if source_sha256() != source:
            raise ValueError("release inputs changed during preparation")
        (directory / "candidate.json").write_text(
            json.dumps(
                {
                    "release_source_sha256": source,
                    "runtime": {name: claims[name] for name in RELEASE_FAMILIES},
                    "supporting": {name: claims[name] for name in SUPPORT_FAMILIES},
                    "local_tag_prefix": prefix,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )
    except BaseException:
        for tag in tagged:
            subprocess.run(
                ["docker", "image", "rm", tag], capture_output=True, timeout=20, check=False
            )
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("family", choices=(*RELEASE_FAMILIES, *SUPPORT_FAMILIES, "prepare"))
    parser.add_argument("local_digest", metavar="IMAGE_ID_OR_NEW_OUTPUT_DIR")
    args = parser.parse_args()
    try:
        if args.family == "prepare":
            prepare(Path(args.local_digest))
        else:
            print(json.dumps(inventory(args.family, args.local_digest), sort_keys=True))
        return 0
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
        SandboxError,
    ) as exc:
        print(f"Local runtime inventory unavailable: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
