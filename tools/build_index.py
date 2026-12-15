#!/usr/bin/env python3
"""Build index.json from the cells/ folder of a checkout of main.

Usage: build_index.py [--repo PATH]

Every cell is checked with the same rules as validate.py; a cell that fails is left out
of the index with a warning on stderr. The output is sorted by slug and stable: the same
cells give the same bytes. Standard library only.
"""

import argparse
import json
import os
import stat
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import validate as v  # noqa: E402


def _reader(path, limit):
    def read():
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as fh:
            return fh.read(limit + 1)
    return read


def _file(path):
    st = os.lstat(path)
    limit = max(v.MAX_JSON_BYTES, v.MAX_PHOTO_BYTES)
    return v.FileRef(stat.S_ISREG(st.st_mode), st.st_size, _reader(path, limit))


def cell_files(folder):
    """{path inside the cell folder: FileRef}. Folders other than photos/ and programs/,
    and anything that is not a plain file, end up as entries that check_cell rejects."""
    files = {}
    for entry in sorted(os.scandir(folder), key=lambda e: e.name):
        if entry.is_dir(follow_symlinks=False):
            if entry.name not in ("photos", "programs"):
                files[entry.name + "/"] = v.FileRef(False, 0, lambda: b"")
                continue
            for sub in sorted(os.scandir(entry.path), key=lambda e: e.name):
                files[f"{entry.name}/{sub.name}"] = _file(sub.path)
        else:
            files[entry.name] = _file(entry.path)
    return files


def build(repo):
    """The index as a dict, and the warnings for cells that were left out."""
    cells_dir = os.path.join(repo, "cells")
    cells = []
    warnings = []
    names = sorted(os.listdir(cells_dir)) if os.path.isdir(cells_dir) else []
    for slug in names:
        path = os.path.join(cells_dir, slug)
        if not os.path.isdir(path) or os.path.islink(path):
            continue  # cells/.gitkeep
        if not v.valid_slug(slug):
            warnings.append(f"skipped cells/{v.show(slug)}: not a valid slug")
            continue
        problems, data = v.check_cell(slug, cell_files(path))
        if problems:
            warnings += [f"skipped cells/{slug}: {p}" for p in problems]
            continue
        entry = {"slug": slug}
        for k in v.CELL_FIELDS:
            entry[k] = data["cell"][k]
        entry["photos"] = data["photos"]
        entry["programs"] = [
            {
                "file": rel[len("programs/"):],
                "by": login,
                "name": d["name"],
                "note": d["note"],
                "program": {k: d["program"][k] for k in v.PROGRAM_FIELDS},
            }
            for rel, login, d in data["programs"]
        ]
        cells.append(entry)
    return {"version": 1, "cells": cells}, warnings


def render(index):
    return (json.dumps(index, ensure_ascii=False, indent=1) + "\n").encode("utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build index.json from cells/.")
    ap.add_argument("--repo", default=".")
    args = ap.parse_args(argv)
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    index, warnings = build(args.repo)
    for w in warnings:
        print("WARNING: " + w, file=sys.stderr)
    out = os.path.join(args.repo, "index.json")
    tmp = out + ".tmp"
    with open(tmp, "wb") as fh:
        fh.write(render(index))
    os.replace(tmp, out)
    print(f"index.json: {len(index['cells'])} cells")
    return 0


if __name__ == "__main__":
    sys.exit(main())
