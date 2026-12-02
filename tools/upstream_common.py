"""Shared plumbing for the pinned upstream references behind the Proving Grounds docs."""

import hashlib
import json
import os
import tomllib
import urllib.request
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


PROVING_DIR = REPO_ROOT / "tests" / "proving"


@dataclass(frozen=True, kw_only=True, slots=True)
class Drift:
    path: str
    pinned: str
    upstream: str


def git_blob_sha(data: bytes) -> str:
    """The SHA-1 git assigns a blob, so offline pins compare directly against the GitHub API."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def http_get(url: str) -> bytes:
    headers = {"User-Agent": "pgdorm-upstream-drift"}
    # Unauthenticated GitHub API calls are capped at 60 per hour; a token lifts that.
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        body: bytes = resp.read()
        return body


def github_listing(repo: str, ref: str, path: str) -> dict[str, str]:
    url = f"https://api.github.com/repos/{repo}/contents/{path}?ref={ref}"
    entries = json.loads(http_get(url))
    return {e["path"]: e["sha"] for e in entries if e["type"] == "file"}


def pinned(source: str) -> dict[str, object]:
    return tomllib.loads((PROVING_DIR / source / "source.toml").read_text(encoding="utf-8"))


def toml_str(s: str) -> str:
    return json.dumps(s, ensure_ascii=False)
