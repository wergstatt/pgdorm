"""Schemas that only exist after an upstream release image runs its own migrations."""

import hashlib
import json
import re
import subprocess
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from upstream_common import PROVING_DIR, REPO_ROOT, Drift, http_get, pinned, toml_str


@dataclass(frozen=True, kw_only=True, slots=True)
class ImageDump:
    """A schema that only exists after the upstream release image runs its own migrations."""

    name: str
    registry: str  # "dockerhub" or "ghcr"
    repo: str
    tag_pattern: str  # stable release tags, e.g. r"3\.\d+\.\d+"
    migrate: tuple[str, ...]  # command run in the upstream image
    env_dsn: str  # env var the image reads its database URL from
    dsn_scheme: str
    title: str
    licence: str
    extra_env: tuple[str, ...] = ()


IMAGE_SOURCES: dict[str, ImageDump] = {}


def version_key(tag: str) -> tuple[int, ...]:
    return tuple(int(p) for p in tag.split("."))


def registry_tags(src: ImageDump) -> dict[str, str]:
    """Stable release tag -> manifest digest, straight from the registry API."""
    if src.registry == "dockerhub":
        url = f"https://hub.docker.com/v2/repositories/{src.repo}/tags?page_size=100&ordering=last_updated"
        results = json.loads(http_get(url))["results"]
        return {t["name"]: t["digest"] for t in results if re.fullmatch(src.tag_pattern, t["name"])}
    token = json.loads(http_get(f"https://ghcr.io/token?scope=repository:{src.repo}:pull"))["token"]
    headers = {"Authorization": f"Bearer {token}"}
    names: list[str] = []
    page: str | None = f"https://ghcr.io/v2/{src.repo}/tags/list?n=1000"
    while page is not None:  # the registry pages tag lists through `Link: <...>; rel="next"`
        with urllib.request.urlopen(
            urllib.request.Request(page, headers=headers), timeout=30
        ) as resp:
            names += [
                t for t in json.loads(resp.read())["tags"] if re.fullmatch(src.tag_pattern, t)
            ]
            link = re.match(r"<([^>]+)>", resp.headers.get("Link", ""))
        page = f"https://ghcr.io{link.group(1)}" if link else None
    digests: dict[str, str] = {}
    for tag in sorted(names, key=version_key)[-3:]:
        head = urllib.request.Request(
            f"https://ghcr.io/v2/{src.repo}/manifests/{tag}",
            method="HEAD",
            headers={
                **headers,
                "Accept": "application/vnd.oci.image.index.v1+json, "
                "application/vnd.docker.distribution.manifest.list.v2+json",
            },
        )
        with urllib.request.urlopen(head, timeout=30) as resp:
            digests[tag] = resp.headers["Docker-Content-Digest"]
    return digests


def image_drift(src: ImageDump, tags: dict[str, str]) -> list[Drift]:
    pin = pinned(src.name)
    tag, digest = str(pin["tag"]), str(pin["digest"])
    found: list[Drift] = []
    if tags.get(tag, digest) != digest:
        found.append(Drift(path=f"{src.repo}:{tag}", pinned=digest, upstream=tags[tag]))
    newer = [t for t in tags if version_key(t) > version_key(tag)]
    if newer:
        latest = max(newer, key=version_key)
        found.append(Drift(path=f"{src.repo} release", pinned=tag, upstream=latest))
    return found


def verify_image(src: ImageDump) -> list[str]:
    dump = PROVING_DIR / src.name / "schema.sql"
    sha = hashlib.sha256(dump.read_bytes()).hexdigest() if dump.is_file() else "<missing>"
    if sha != pinned(src.name)["schema_sha256"]:
        return [f"{dump.relative_to(REPO_ROOT)}: does not match its pin"]
    return []


def docker(*args: str) -> str:
    out = subprocess.run(["docker", *args], capture_output=True, text=True, check=True)
    return out.stdout


def refresh_image(src: ImageDump, tag: str | None) -> Path:
    """Run the release image's migrations against a scratch PostgreSQL 18, then pg_dump."""
    tag = tag or max(registry_tags(src), key=version_key)
    image = f"{'ghcr.io/' if src.registry == 'ghcr' else ''}{src.repo}:{tag}"
    docker("pull", "-q", image)
    digest = docker("inspect", "--format", "{{index .RepoDigests 0}}", image).strip().split("@")[1]
    name = f"pgdorm-refresh-{src.name}"
    docker("network", "create", name)
    try:
        docker(
            "run", "-d", "--rm", "--name", name, "--network", name,
            "-e", "POSTGRES_PASSWORD=refresh", "postgres:18-alpine",
        )  # fmt: skip
        # TCP readiness: during initdb the temporary server listens on the Unix socket only.
        docker(
            "exec", name, "sh", "-c", "until pg_isready -h 127.0.0.1 -U postgres; do sleep 1; done"
        )
        dsn = f"{src.dsn_scheme}://postgres:refresh@{name}:5432/postgres"
        env = [arg for pair in (f"{src.env_dsn}={dsn}", *src.extra_env) for arg in ("-e", pair)]
        docker("run", "--rm", "--network", name, *env, image, *src.migrate)
        dump = docker(
            "exec", name, "pg_dump", "-U", "postgres", "--schema-only", "--no-owner",
            "--no-privileges", "-n", "public", "postgres",
        )  # fmt: skip
    finally:
        subprocess.run(["docker", "stop", name], capture_output=True, check=False)
        subprocess.run(["docker", "network", "rm", name], capture_output=True, check=False)
    # pg_dump 18 brackets dumps with `\restrict <random key>`; drop it so refreshes are stable.
    dump = re.sub(r"(?m)^\\(un)?restrict .*\n", "", dump)
    root = PROVING_DIR / src.name
    root.mkdir(parents=True, exist_ok=True)
    (root / "schema.sql").write_text(dump, encoding="utf-8")
    lines = [
        "# Generated by `python tools/upstream_refs.py refresh`; do not edit by hand.",
        f"name = {toml_str(src.title)}",
        f'image = "{image}"',
        f'tag = "{tag}"',
        f'digest = "{digest}"',
        f"migrate = {toml_str(' '.join(src.migrate))}",
        f'retrieved = "{datetime.now(UTC).date().isoformat()}"',
        f'licence = "{src.licence}"',
        f'schema_sha256 = "{hashlib.sha256(dump.encode()).hexdigest()}"',
    ]
    manifest = root / "source.toml"
    manifest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return manifest
