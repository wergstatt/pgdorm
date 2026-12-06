import hashlib
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from archmap.paths import CRATES_DIR, REPO_ROOT

_CACHE_DIR = REPO_ROOT / ".cache" / "archmap"

# Related external crates collapse into one node on the crate map.
FAMILIES = (
    ("arrow", re.compile(r"^arrow(-|$)")),
    ("rustls", re.compile(r"rustls|^webpki-roots$")),
    ("pyo3", re.compile(r"^pyo3")),
)
_NODE_RE = re.compile(r'^\s*"(?P<id>[^"]+)" \[label="(?P<kind>[^|"]*)\|')
_EDGE_RE = re.compile(r'^\s*"(?P<src>[^"]+)" -> "(?P<dst>[^"]+)" \[label="uses"')


@dataclass(frozen=True, kw_only=True, slots=True)
class Crate:
    name: str
    internal: tuple[str, ...]
    external: tuple[str, ...]


@dataclass(frozen=True, kw_only=True, slots=True)
class RustModules:
    crate: str
    modules: tuple[str, ...]
    edges: tuple[tuple[str, str], ...]


def _cargo_env() -> dict[str, str]:
    env = dict(os.environ)
    extra = ["/opt/homebrew/opt/rustup/bin", str(Path.home() / ".cargo" / "bin")]
    env["PATH"] = os.pathsep.join([*extra, env.get("PATH", "")])
    return env


def family(dep: str) -> str:
    return next((name for name, rx in FAMILIES if rx.search(dep)), dep)


def crates() -> list[Crate]:
    out = subprocess.run(
        ["cargo", "metadata", "--no-deps", "--format-version", "1", "--offline"],
        cwd=REPO_ROOT,
        env=_cargo_env(),
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    packages = json.loads(out)["packages"]
    members = {p["name"] for p in packages}
    result: list[Crate] = []
    for pkg in sorted(packages, key=lambda p: str(p["name"])):
        deps = [d for d in pkg["dependencies"] if d["kind"] is None]
        result.append(
            Crate(
                name=pkg["name"],
                internal=tuple(sorted(d["name"] for d in deps if d["name"] in members)),
                external=tuple(
                    sorted({family(d["name"]) for d in deps if d["name"] not in members})
                ),
            )
        )
    return result


def cargo_available() -> bool:
    return shutil.which("cargo", path=_cargo_env()["PATH"]) is not None


def cargo_modules_available() -> bool:
    return shutil.which("cargo-modules", path=_cargo_env()["PATH"]) is not None


def _enclosing(item: str, modules: set[str]) -> str:
    parts = item.split("::")
    while parts and "::".join(parts) not in modules:
        parts.pop()
    return "::".join(parts)


def _rust_tree_hash() -> str:
    h = hashlib.sha256()
    paths = [
        REPO_ROOT / "Cargo.toml",
        *sorted(CRATES_DIR.rglob("Cargo.toml")),
        *sorted(CRATES_DIR.rglob("*.rs")),
    ]
    for p in paths:
        if p.is_file():
            h.update(p.relative_to(REPO_ROOT).as_posix().encode("utf-8"))
            h.update(b"\x00")
            h.update(p.read_bytes())
            h.update(b"\x00")
    return h.hexdigest()


def rust_modules(crate: str) -> RustModules:
    """Module-level `use` graph of one crate, resolved by rust-analyzer via cargo-modules."""
    cache_file = _CACHE_DIR / f"cargo-modules-{crate}-{_rust_tree_hash()[:16]}.dot"
    if cache_file.is_file():
        dot = cache_file.read_text(encoding="utf-8")
    else:
        dot = subprocess.run(
            [
                "cargo", "modules", "dependencies", "--package", crate, "--lib",
                "--no-externs", "--no-sysroot", "--no-owns",
            ],
            cwd=REPO_ROOT,
            env=_cargo_env(),
            check=True,
            capture_output=True,
            text=True,
        ).stdout  # fmt: skip
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(dot, encoding="utf-8")
    modules: set[str] = set()
    raw: list[tuple[str, str]] = []
    for line in dot.splitlines():
        if m := _NODE_RE.match(line):
            if m["kind"] == "crate" or m["kind"].endswith("mod"):
                modules.add(m["id"])
        elif m := _EDGE_RE.match(line):
            raw.append((m["src"], m["dst"]))
    edges = {(_enclosing(s, modules), _enclosing(d, modules)) for s, d in raw}
    return RustModules(
        crate=crate,
        modules=tuple(sorted(modules)),
        edges=tuple(sorted((s, d) for s, d in edges if s and d and s != d)),
    )


def module_file(crate: str, module: str) -> Path | None:
    src = CRATES_DIR / crate / "src"
    parts = module.split("::")[1:]
    if not parts:
        return src / "lib.rs"
    for candidate in (src.joinpath(*parts).with_suffix(".rs"), src.joinpath(*parts, "mod.rs")):
        if candidate.is_file():
            return candidate
    return None
