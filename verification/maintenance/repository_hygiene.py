"""Audit source artifacts and retired paths; archive runtime files with receipts.

Only layout logs/EXT/scratch `_*.tcl` and repository-root waveform/EXT/openEMS
dump files are selected. Test fixtures, circuit sources, results and release
baselines are outside this set.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil

from serdes_flow.project import ROOT


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def runtime_files():
    files = set()
    analog_dir = ROOT / "analog"
    if analog_dir.is_dir():
        for p in analog_dir.rglob("*"):
            if "layout" not in p.relative_to(ROOT).parts or not p.is_file() or p.is_symlink():
                continue
            if p.suffix in (".log", ".ext") or (p.suffix == ".tcl" and p.name.startswith("_")):
                files.add(p)
    files.update(
        p for p in ROOT.iterdir()
        if p.is_file() and not p.is_symlink()
        and (p.suffix in (".vcd", ".raw", ".fst", ".ext") or p.name in ("et", "ht"))
    )
    return sorted(files)


def retirement_records(root=None):
    root = ROOT if root is None else Path(root)
    for catalog in sorted((root / "results/catalog").glob("retired_*.json")):
        for row in json.loads(catalog.read_text())["files"]:
            relative = Path(row["former_path"])
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError(f"Invalid retired path in {catalog}: {relative}")
            yield catalog, relative, row


def restored_retired_files():
    """Detect regeneration even when a retired path is ignored or a broken link."""
    restored = set()
    for _, relative, _ in retirement_records():
        path = ROOT / relative
        if path.exists() or path.is_symlink():
            restored.add(path)
    return sorted(restored)


def verify_retired():
    checked = 0
    issues = []
    for catalog, relative, row in retirement_records():
        location = row.get("archive") or row.get("archive_path")
        if not location:
            issues.append(f"{catalog.name}: {relative}: missing archive path")
            continue
        path = ROOT / location
        if not path.is_file():
            issues.append(f"{catalog.name}: {relative}: missing archive {path}")
            continue
        if path.stat().st_size != row["bytes"] or digest(path) != row["sha256"]:
            issues.append(f"{catalog.name}: {relative}: archive size or SHA-256 mismatch")
            continue
        checked += 1
    return checked, issues


def archive(output):
    output = output.resolve()
    if not output.is_relative_to(ROOT / "results"):
        raise ValueError("Archive must be under results/")
    output.mkdir(parents=True, exist_ok=False)
    records = []
    for source in runtime_files():
        relative = source.relative_to(ROOT)
        target = output / "files" / relative
        expected = digest(source)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        if digest(target) != expected or digest(source) != expected:
            raise ValueError(f"Artifact changed while archiving: {relative}")
        records.append(dict(former_path=str(relative), archive=str(target.relative_to(ROOT)),
                            sha256=expected, bytes=target.stat().st_size))
    manifest = output / "manifest.json"
    manifest.write_text(json.dumps(dict(kind="source_runtime_artifacts", files=records), indent=2) + "\n")
    # All copies and the receipt exist before any source is removed.
    for row in records:
        source = ROOT / row["former_path"]
        if digest(source) != row["sha256"]:
            raise ValueError(f"Artifact changed before removal: {source}")
        source.unlink()
    print(f"Archived {len(records)} files; receipt: {manifest.relative_to(ROOT)}")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("audit")
    sub.add_parser("verify-retired", help="Check local archived bytes against all retirement receipts")
    arch = sub.add_parser("archive")
    arch.add_argument("--output-dir", type=Path, required=True)
    args = ap.parse_args()
    if args.command == "archive":
        archive(args.output_dir)
    elif args.command == "verify-retired":
        checked, issues = verify_retired()
        for issue in issues:
            print(issue)
        print(f"Retired archives verified: {checked}; issues: {len(issues)}")
        raise SystemExit(bool(issues))
    else:
        files = runtime_files()
        for path in files:
            print(path.relative_to(ROOT))
        print(f"Runtime artifacts in source directories: {len(files)}")
        restored = restored_retired_files()
        for path in restored:
            print(f"Retired path restored: {path.relative_to(ROOT)}")
        print(f"Restored retired artifacts: {len(restored)}")
        raise SystemExit(bool(files or restored))


if __name__ == "__main__":
    main()
