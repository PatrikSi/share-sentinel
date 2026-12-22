"""Public service inputs shared by the standalone audit and persistence tools.

Read only the supported literal Compose layout. Never expand environment files,
resolve a local tag from a registry or accept a build context from a user flag.
"""

import re
from pathlib import Path

PATTERNS = {
    "postgres": r"postgres:19\.[0-9]+(?:\.[0-9]+)?@sha256:[0-9a-f]{64}",
    "redis": r"redis:8\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}",
    "traefik": r"traefik:v3\.[0-9]+\.[0-9]+@sha256:[0-9a-f]{64}",
}
CONTEXTS = {"postgres": "deploy/postgres", "traefik": "deploy/gateway"}


def service_images(compose: Path) -> dict[str, str]:
    source = compose.read_text(encoding="utf-8")
    refs = {}
    for family, service in (("redis", "redis"), ("postgres", "db"), ("traefik", "gateway")):
        blocks = re.findall(rf"^  {service}:\n((?:    .*\n|\n)*)", source, re.MULTILINE)
        if len(blocks) != 1:
            raise ValueError(f"expected exactly one {service} service")
        images = re.findall(r"^    image: (.*)$", blocks[0], re.MULTILINE)
        builds = re.findall(r"^    build:(.*)$", blocks[0], re.MULTILINE)
        if len(images) != 1:
            raise ValueError(f"expected exactly one {service} image")
        ref = images[0]
        if family in CONTEXTS:
            context = CONTEXTS[family]
            policies = re.findall(r"^    pull_policy: (.*)$", blocks[0], re.MULTILINE)
            if builds != [f" ./{context}"] or policies != ["build"]:
                raise ValueError(f"unexpected {service} build configuration")
            dockerfile = (compose.parent / context / "Dockerfile").read_text(encoding="utf-8")
            bases = re.findall(r"^\s*FROM[ \t]+(.+)$", dockerfile, re.MULTILINE | re.IGNORECASE)
            if len(bases) != 1:
                raise ValueError(f"expected exactly one {service} base")
            ref = bases[0]
            version = ref.partition("@")[0].partition(":")[2].removeprefix("v")
            if images[0] != f"share-sentinel-{Path(context).name}:{version}-local1":
                raise ValueError(f"unexpected {service} local image")
        elif builds:
            raise ValueError(f"unexpected {service} build")
        if not re.fullmatch(PATTERNS[family], ref):
            raise ValueError(f"expected digest-pinned official {family} image")
        refs[family] = ref
    return refs


def build_arguments(root: Path, family: str, iid: Path) -> list[str]:
    return [
        "build", "--load", "--pull", "--no-cache", "--platform", "linux/amd64",
        "--iidfile", str(iid), str(root / CONTEXTS[family]),
    ]


def built_image(iid: Path) -> str:
    image = iid.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("expected an immutable Docker build ID")
    return image
