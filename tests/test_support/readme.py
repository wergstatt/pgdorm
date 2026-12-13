from pathlib import Path


def write_or_check_readme(readme_path: Path, content: str, *, update: bool, check: bool) -> None:
    """Update a generated README on `--update-readmes` or assert zero drift on `--check-readmes`."""
    if update:
        readme_path.write_text(content, encoding="utf-8")
    elif check:
        if not readme_path.exists():
            raise AssertionError(
                f"Missing generated artifact: {readme_path} (run pytest --update-readmes)"
            )
        if readme_path.read_text(encoding="utf-8") != content:
            raise AssertionError(
                f"Artifact drift detected in {readme_path}. Run `uv run pytest --update-readmes`."
            )
