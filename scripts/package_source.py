"""Build a source-review ZIP from the project files, independent of Git staging."""
import argparse
from pathlib import Path
import stat
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
PREFIX = "AgentStudio/"
DESKTOP = "apps/desktop/"
FILES = (
    ".gitignore", "pyproject.toml", "README.md",
    "docs/architecture.md", "docs/macOS桌面复验说明.md",
    "docs/adr/0001-p4-collaboration-boundaries.md",
    "docs/adr/0002-independent-evaluation.md", "docs/adr/0003-learning-provenance.md",
    DESKTOP + "package.json", DESKTOP + "package-lock.json", DESKTOP + "index.html",
    DESKTOP + "tsconfig.json", DESKTOP + "vite.config.ts",
)
TREES = {
    "agent_platform": {".py", ".json"},
    "scripts": {".py", ".in", ".command"},
    "tests": {".py", ".json"},
    DESKTOP + "electron": {".cts", ".json"},
    DESKTOP + "src": {".vue", ".ts", ".css"},
    DESKTOP + "scripts": {".cjs"},
    DESKTOP + "tests": {".cjs"},
    DESKTOP + "shared": {".ts"},
}


def review_files():
    paths = {ROOT / name for name in FILES}
    for directory, extensions in TREES.items():
        for path in (ROOT / directory).rglob("*"):
            parts = path.relative_to(ROOT).parts
            if any(part.startswith(".") or part == "__pycache__" for part in parts):
                continue
            if path.is_file() and path.suffix in extensions:
                paths.add(path)
    license_file = ROOT / "LICENSE"
    if license_file.is_file():
        paths.add(license_file)
    return sorted(paths)


def add_source(archive, path):
    name = path.relative_to(ROOT).as_posix()
    if path.is_symlink() or not path.resolve(strict=True).is_relative_to(ROOT):
        raise ValueError(f"Unexpected source path: {name}")
    data = path.read_bytes()
    if name == "README.md":
        data = data.split(b"<!-- end-source-readme -->", 1)[0].rstrip() + b"\n"
    info = ZipInfo(PREFIX + name)
    info.create_system = 3
    mode = 0o755 if path.suffix == ".command" else 0o644
    info.external_attr = (stat.S_IFREG | mode) << 16
    archive.writestr(info, data, compress_type=ZIP_DEFLATED)


def build(target):
    target.parent.mkdir(parents=True, exist_ok=True)
    destination = target.open("xb")
    try:
        with destination, ZipFile(destination, "w") as archive:
            for path in review_files():
                add_source(archive, path)
        with ZipFile(target) as archive:
            if archive.testzip() is not None:
                raise ValueError("Invalid source archive")
            return len(archive.infolist())
    except BaseException:
        target.unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="New source-review ZIP path")
    output = parser.parse_args().out
    print(f"{build(output)} files: {output}")
