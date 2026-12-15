#!/usr/bin/env python3
"""Check a pull request to the cell database.

Usage: validate.py --repo PATH --base SHA --head SHA --author LOGIN

The pull request is read only as git objects (diff-tree, ls-tree, cat-file). Nothing
from it is checked out, imported or run. Standard library only.

Exit 0: accepted.
Exit 1: rejected; one "REJECTED: ..." line per reason on stdout.
Exit 2: the pull request changes something outside cells/; one "SKIP: ..." line.
Exit 3: usage or internal error (see stderr); the pull request is left alone.

The limit of 10 pull requests per author per day is checked by the workflow.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import traceback
import unicodedata

MAX_JSON_BYTES = 8 * 1024
MAX_PHOTO_BYTES = 600 * 1024
MAX_SLUG = 64
MAX_PROGRAM_NAME = 40  # the <naam> part of a program file name
MAX_LOGIN = 39
MAX_REASONS = 30
MAX_CHANGED_FILES = 50  # one cell: cell.json, 5 photos and programs; more is abuse

SIZES = (
    "AAAA", "AAA", "AA", "C", "D", "10440", "14500", "16340", "18350", "18650", "21700",
    "26650", "other",
)

# ---------- Charger limits ----------
# Copied from app/src/protocol.rs: the voltage tables (CHG_VOL_*, DCHG_VOL_*, STORE_VOL_*,
# RST_VOL_*), Program::limits() and the ranges in Program::clamp(). Keep them in sync.
# Order: LiIon, LiFe, LiIo4.35, NiMH, NiCd, NiZn, Eneloop, RAM, LTO, Na-ion.
TYPE_NAMES = (
    "LiIon", "LiFe", "LiIo4.35", "NiMH", "NiCd", "NiZn", "Eneloop", "RAM", "LTO", "Na-ion",
)
MAX_TYPE = 9
CHG_VOL_L = (4000, 3400, 4100, 1470, 1470, 1850, 1480, 1400, 2600, 3200)
CHG_VOL_H = (4250, 3650, 4400, 1800, 1800, 1950, 1800, 1700, 2900, 4150)
DCHG_VOL_L = (2500, 2000, 2650, 100, 100, 1000, 500, 700, 1500, 1500)
DCHG_VOL_H = (3650, 3150, 3750, 1100, 1100, 1300, 1000, 1300, 2250, 3500)
STORE_VOL_L = (3650, 3150, 3750, 0, 0, 0, 0, 0, 2250, 3100)
STORE_VOL_H = (4000, 3400, 4100, 0, 0, 0, 0, 0, 2600, 3100)
RST_VOL_L = (3980, 3380, 4080, 1300, 1300, 1500, 1300, 1400, 2580, 3180)
RST_VOL_H = (4180, 3580, 4330, 1450, 1450, 1880, 1450, 1500, 2830, 3980)
MODE_STORAGE = 2  # Storage for Li types, Break-in for Ni types
TYPE_NIZN = 5

# Fields of Program in protocol.rs, in that order. All are required.
PROGRAM_FIELDS = (
    "batt_type", "capacity", "mode", "charge_current", "discharge_current",
    "discharge_end_v", "charge_end_v", "charge_end_current", "discharge_end_current",
    "cycle_count", "rest_min", "d_rest_min", "cycle_mode", "peak_sense_mv", "trickle_ma",
    "restart_v", "cut_temp_c", "cut_time_min",
)
UNITS = {
    "capacity": " mAh", "charge_current": " mA", "discharge_current": " mA",
    "discharge_end_v": " mV", "charge_end_v": " mV", "charge_end_current": " mA",
    "discharge_end_current": " mA", "rest_min": " min", "d_rest_min": " min",
    "peak_sense_mv": " mV", "trickle_ma": " mA", "restart_v": " mV", "cut_temp_c": " °C",
    "cut_time_min": " min",
}
CELL_FIELDS = ("brand", "model", "size", "batt_type", "capacity_mah", "note", "submitted_by")
PROGRAM_FILE_FIELDS = ("name", "note", "program")


def is_li(t):
    return t < 3 or t == 8 or t == 9


# ---------- Names ----------
_PART = r"[a-z0-9]+(?:-[a-z0-9]+)*"
PART_RE = re.compile(_PART, re.ASCII)
PHOTO_RE = re.compile(r"photos/([1-5])\.(jpg|png)", re.ASCII)
PROGRAM_RE = re.compile(r"programs/(" + _PART + r")--(" + _PART + r")\.json", re.ASCII)
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}", re.ASCII)
_SAFE = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/-")


def valid_slug(s):
    return isinstance(s, str) and len(s) <= MAX_SLUG and PART_RE.fullmatch(s) is not None


def valid_login(s):
    return isinstance(s, str) and len(s) <= MAX_LOGIN and PART_RE.fullmatch(s) is not None


def show(s, limit=100):
    """Untrusted text made safe for a comment line: no markup, mentions or line breaks."""
    if isinstance(s, bytes):
        s = s.decode("utf-8", "replace")
    s = str(s)
    out = "".join(c if c in _SAFE else "?" for c in s[:limit])
    return out + ("..." if len(s) > limit else "")


def classify(rel):
    """What a path inside a cell folder is: ("cell",), ("photo", n, ext),
    ("program", login, name) or None when the name is not allowed."""
    if rel == "cell.json":
        return ("cell",)
    m = PHOTO_RE.fullmatch(rel)
    if m:
        return ("photo", int(m.group(1)), m.group(2))
    m = PROGRAM_RE.fullmatch(rel)
    if m and len(m.group(1)) <= MAX_LOGIN and len(m.group(2)) <= MAX_PROGRAM_NAME:
        return ("program", m.group(1), m.group(2))
    return None


def split_cell_path(path):
    """(slug, rel) for a path inside a cell folder cells/<slug>/, else None."""
    parts = path.split("/")
    if len(parts) < 3 or parts[0] != "cells" or not valid_slug(parts[1]):
        return None
    return parts[1], "/".join(parts[2:])


# ---------- File contents ----------
_BAD_CATEGORIES = {"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"}


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def text_problem(v, lo, hi):
    if not isinstance(v, str):
        return "must be text"
    if not lo <= len(v) <= hi:
        return f"must be {lo} to {hi} characters long"
    if lo > 0 and not v.strip():
        return "must not be blank"
    if any(unicodedata.category(c) in _BAD_CATEGORIES for c in v):
        return "contains control or invisible characters"
    return None


def key_problems(obj, fields, prefix=""):
    out = [f"unknown field {prefix}{show(k, 40)}" for k in obj if k not in fields]
    out += [f"missing field {prefix}{k}" for k in fields if k not in obj]
    return out


class _BadJson(ValueError):
    pass


def parse_json(data):
    """(value, None) or (None, reason). Strict: UTF-8, no duplicate keys, no NaN."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return None, "is not valid UTF-8"

    def no_duplicates(pairs):
        d = {}
        for k, v in pairs:
            if k in d:
                raise _BadJson("has a duplicate field")
            d[k] = v
        return d

    def no_constant(_name):
        raise _BadJson("contains NaN or Infinity")

    try:
        return json.loads(text, object_pairs_hook=no_duplicates, parse_constant=no_constant), None
    except _BadJson as e:
        return None, str(e)
    except (ValueError, RecursionError):
        return None, "is not valid JSON"


def cell_problems(c):
    if not isinstance(c, dict):
        return ["must be a JSON object"]
    out = key_problems(c, CELL_FIELDS)
    if out:
        return out
    for k, lo, hi in (("brand", 1, 60), ("model", 1, 60), ("note", 0, 300)):
        p = text_problem(c[k], lo, hi)
        if p:
            out.append(f"{k} {p}")
    if c["size"] not in SIZES:
        out.append("size must be one of " + ", ".join(SIZES))
    if not is_int(c["batt_type"]) or not 0 <= c["batt_type"] <= MAX_TYPE:
        out.append(f"batt_type must be a whole number 0..{MAX_TYPE}")
    if not is_int(c["capacity_mah"]) or not 1 <= c["capacity_mah"] <= 50000:
        out.append("capacity_mah must be a whole number 1..50000")
    if not valid_login(c["submitted_by"]):
        out.append("submitted_by must be a GitHub login in lower case")
    return out


def program_file_problems(d):
    """Shape of a program file; the program's values are checked by program_problems."""
    if not isinstance(d, dict):
        return ["must be a JSON object"]
    out = key_problems(d, PROGRAM_FILE_FIELDS)
    if out:
        return out
    for k, lo, hi in (("name", 1, 60), ("note", 0, 300)):
        p = text_problem(d[k], lo, hi)
        if p:
            out.append(f"{k} {p}")
    if not isinstance(d["program"], dict):
        out.append("program must be a JSON object")
    else:
        out += key_problems(d["program"], PROGRAM_FIELDS, "program.")
    return out


def program_problems(p, cell_type=None):
    """A program against the charger's limits for its battery type (protocol.rs)."""
    bad = [k for k in PROGRAM_FIELDS if not is_int(p[k])]
    if bad:
        return [f"program.{k} must be a whole number" for k in bad]
    out = []
    t = p["batt_type"]
    if not 0 <= t <= MAX_TYPE:
        return [f"program.batt_type is {t}, allowed 0..{MAX_TYPE}"]
    if cell_type is not None and t != cell_type:
        out.append(f"program.batt_type {t} does not match the cell's batt_type {cell_type}")
    name = TYPE_NAMES[t]

    def rng(k, lo, hi, off=False, per_type=False):
        v = p[k]
        if (off and v == 0) or lo <= v <= hi:
            return
        u = UNITS.get(k, "")
        allowed = ("0 (off) or " if off else "") + f"{lo}..{hi}{u}"
        for_type = f" for {name}" if per_type else ""
        out.append(f"program.{k} is {v}{u}, allowed {allowed}{for_type}")

    mode = p["mode"]
    rng("mode", 0, 4)
    if mode == MODE_STORAGE and t == TYPE_NIZN:
        out.append("program.mode 2 (Break-in) is not available for NiZn")
    rng("capacity", 100, 50000, off=True)
    if p["capacity"] == 0 and not is_li(t) and mode == MODE_STORAGE:
        out.append("program.capacity is 0 (off), but Break-in needs the capacity")
    rng("charge_current", 50, 3000)
    rng("discharge_current", 50, 2000)
    if is_li(t) and mode == MODE_STORAGE:
        rng("charge_end_v", STORE_VOL_L[t], STORE_VOL_H[t], per_type=True)
    else:
        rng("charge_end_v", CHG_VOL_L[t], CHG_VOL_H[t], per_type=True)
    rng("discharge_end_v", DCHG_VOL_L[t], DCHG_VOL_H[t], per_type=True)
    rng("restart_v", RST_VOL_L[t], RST_VOL_H[t], off=True, per_type=True)
    rng("charge_end_current", 0, max(p["charge_current"], 0))
    rng("discharge_end_current", 0, max(p["discharge_current"], 0))
    rng("cycle_count", 1, 99)
    rng("rest_min", 0, 240)
    rng("d_rest_min", 0, 240)
    rng("cycle_mode", 0, 3)
    rng("peak_sense_mv", 0, 20)
    rng("trickle_ma", 0, 300)
    rng("cut_temp_c", 20, 70, off=True)
    rng("cut_time_min", 0, 1440)
    return out


def photo_problem(ext, data):
    if ext == "jpg" and data[:3] == b"\xff\xd8\xff":
        return None
    if ext == "png" and data[:8] == b"\x89PNG\r\n\x1a\n":
        return None
    kind = "JPEG" if ext == "jpg" else "PNG"
    return f"is not a {kind} file (its first bytes do not match .{ext})"


class FileRef:
    """A file of a cell: whether it is a plain file, its size, and how to read it."""

    def __init__(self, regular, size, read):
        self.regular = regular
        self.size = size
        self.read = read


def check_cell(slug, files):
    """Check a whole cell folder. `files` maps paths inside cells/<slug>/ to FileRef.
    Returns (problems, data); data has "cell", "photos" and "programs" when there are no
    problems."""
    where = f"cells/{slug}/"
    problems = []
    cell = None
    has_cell_json = False
    photos = {}
    photo_names = 0
    programs = []
    program_names = 0
    for rel in sorted(files):
        f = files[rel]
        kind = classify(rel)
        label = where + show(rel)
        if kind is None:
            problems.append(f"{label}: this file name is not allowed in a cell folder")
            continue
        if not f.regular:
            problems.append(f"{label}: must be a plain file (no symlink, submodule or executable)")
            continue
        if kind[0] == "photo":
            photo_names += 1
            n, ext = kind[1], kind[2]
            if n in photos:
                problems.append(f"{label}: there is already a photo number {n}")
                continue
            if f.size > MAX_PHOTO_BYTES:
                problems.append(f"{label}: is {f.size} bytes, at most {MAX_PHOTO_BYTES} allowed")
                continue
            p = photo_problem(ext, f.read())
            if p:
                problems.append(f"{label}: {p}")
                continue
            photos[n] = rel
            continue
        if f.size > MAX_JSON_BYTES:
            problems.append(f"{label}: is {f.size} bytes, at most {MAX_JSON_BYTES} allowed")
            if kind[0] == "cell":
                has_cell_json = True
            else:
                program_names += 1
            continue
        data, err = parse_json(f.read())
        if kind[0] == "cell":
            has_cell_json = True
            errs = [err] if err else cell_problems(data)
            if errs:
                problems += [f"{label}: {e}" for e in errs]
            else:
                cell = data
        else:
            program_names += 1
            errs = [err] if err else program_file_problems(data)
            if errs:
                problems += [f"{label}: {e}" for e in errs]
            else:
                programs.append((rel, kind[1], data))
    if not has_cell_json:
        problems.append(f"{where}cell.json is missing")
    if photo_names == 0:
        problems.append(f"cells/{slug}: a cell needs at least 1 photo "
                        "(photos/1.jpg or photos/1.png)")
    if program_names == 0:
        problems.append(f"cells/{slug}: a cell needs at least 1 program "
                        "(programs/<login>--<name>.json)")
    cell_type = cell["batt_type"] if cell else None
    for rel, _login, d in programs:
        problems += [f"{where}{rel}: {e}" for e in program_problems(d["program"], cell_type)]
    if problems:
        return problems, None
    return [], {
        "cell": cell,
        "photos": [photos[n] for n in sorted(photos)],
        "programs": [(rel, login, d) for rel, login, d in sorted(programs, key=lambda x: x[0])],
    }


# ---------- Git ----------
class GitError(Exception):
    pass


class Change:
    def __init__(self, old_mode, new_mode, old_sha, new_sha, status, path):
        self.old_mode = old_mode
        self.new_mode = new_mode
        self.old_sha = old_sha
        self.new_sha = new_sha
        self.status = status
        self.path = path


def _path(b):
    return b.decode("utf-8", "surrogateescape")


class Git:
    """Read-only access to the objects of a repository."""

    def __init__(self, repo):
        self.repo = repo
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_NO_REPLACE_OBJECTS="1", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        self.env = env

    def run(self, *args, stdin=None, ok=(0,)):
        cmd = ["git", "--no-replace-objects", "--literal-pathspecs", "-C", self.repo, *args]
        p = subprocess.run(cmd, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           env=self.env)
        if p.returncode not in ok:
            err = p.stderr.decode("utf-8", "replace").strip()[:300]
            raise GitError(f"git {args[0]} failed ({p.returncode}): {err}")
        return p

    def commit(self, sha):
        if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
            raise GitError("expected a full commit SHA in lower case")
        p = self.run("rev-parse", "--verify", "--quiet", sha + "^{commit}", ok=(0, 1))
        if p.returncode != 0:
            raise GitError(f"{sha} is not a commit in this repository")
        return p.stdout.decode().strip()

    def merge_base(self, a, b):
        p = self.run("merge-base", a, b, ok=(0, 1))
        return p.stdout.decode().strip() if p.returncode == 0 else None

    def diff(self, a, b):
        out = self.run("diff-tree", "-r", "-z", "--raw", "--no-renames", a, b).stdout
        tokens = out.split(b"\0")
        changes = []
        i = 0
        while i < len(tokens) and tokens[i]:
            meta = tokens[i].decode("ascii")
            if not meta.startswith(":"):
                raise GitError("unexpected diff-tree output")
            old_mode, new_mode, old_sha, new_sha, status = meta[1:].split()
            if status[0] in "RC":
                raise GitError("unexpected rename or copy in diff-tree output")
            path = _path(tokens[i + 1])
            changes.append(Change(old_mode, new_mode, old_sha, new_sha, status, path))
            i += 2
        return changes

    def ls_tree(self, commit, folder):
        """{path: (mode, type, sha)} for everything under folder/ in commit."""
        out = self.run("ls-tree", "-r", "-z", "--full-tree", commit, "--", folder + "/").stdout
        entries = {}
        for rec in out.split(b"\0"):
            if not rec:
                continue
            meta, _, path = rec.partition(b"\t")
            mode, typ, sha = meta.decode("ascii").split()
            entries[_path(path)] = (mode, typ, sha)
        return entries

    def object_info(self, shas):
        """{sha: (type, size)}; missing objects are left out."""
        shas = sorted(set(shas))
        if not shas:
            return {}
        out = self.run("cat-file", "--batch-check", stdin=("\n".join(shas) + "\n").encode()).stdout
        info = {}
        for line in out.decode("ascii").splitlines():
            parts = line.split()
            if len(parts) == 3:
                info[parts[0]] = (parts[1], int(parts[2]))
        return info

    def blob(self, sha):
        return self.run("cat-file", "blob", sha).stdout


def git_files(git, entries):
    """FileRef per path for {path: (mode, type, sha)}."""
    info = git.object_info(sha for _m, _t, sha in entries.values())
    files = {}
    for path, (mode, _typ, sha) in entries.items():
        typ, size = info.get(sha, (None, 0))
        regular = mode == "100644" and typ == "blob"
        files[path] = FileRef(regular, size, (lambda s=sha: git.blob(s)))
    return files


# ---------- The pull request ----------
def owner_of(files):
    """submitted_by from a cell.json FileRef, or None when it cannot be read."""
    f = files.get("cell.json")
    if f is None or not f.regular or f.size > MAX_JSON_BYTES:
        return None
    data, err = parse_json(f.read())
    if err or not isinstance(data, dict) or not valid_login(data.get("submitted_by")):
        return None
    return data["submitted_by"]


def check_pull_request(git, base, head, author):
    """("ok" | "rejected" | "skip", lines)."""
    base = git.commit(base)
    head = git.commit(head)
    login = author.lower() if isinstance(author, str) and author.isascii() else ""
    if not valid_login(login):
        return "rejected", [f"The GitHub login {show(author, 40)} cannot submit to the database"]

    merge_base = git.merge_base(base, head)
    if merge_base is None:
        return "rejected", ["The pull request has no history in common with main"]
    changes = git.diff(merge_base, head)
    if not changes:
        return "rejected", ["The pull request changes nothing"]

    outside = [c.path for c in changes if not c.path.startswith("cells/")]
    if outside:
        more = f" and {len(outside) - 1} more" if len(outside) > 1 else ""
        return "skip", [f"Changes files outside cells/: {show(outside[0])}{more}. "
                        "Not checked automatically"]

    if len(changes) > MAX_CHANGED_FILES:
        return "rejected", [f"The pull request changes {len(changes)} files, "
                            f"at most {MAX_CHANGED_FILES} allowed"]

    # Rule 1: paths, names and file modes.
    problems = []
    slugs = []
    for c in changes:
        loc = split_cell_path(c.path)
        if loc is None:
            problems.append(f"{show(c.path)}: files must be inside a cell folder cells/<slug>/ "
                            "(slug: a-z, 0-9 and single dashes, at most 64 characters)")
            continue
        slug, rel = loc
        if slug not in slugs:
            slugs.append(slug)
        if classify(rel) is None:
            problems.append(f"{show(c.path)}: this file name is not allowed in a cell folder")
            continue
        modes = {c.old_mode, c.new_mode} - {"000000"}
        if c.status not in ("A", "M", "D", "T") or modes != {"100644"}:
            problems.append(f"{show(c.path)}: must be a plain file "
                            "(no symlink, submodule or executable)")
    if len(slugs) > 1:
        problems.append(f"A pull request can change only one cell; this one changes {len(slugs)}: "
                        + ", ".join(slugs[:5]) + (", ..." if len(slugs) > 5 else ""))
    if problems:
        return "rejected", problems
    slug = slugs[0]
    folder = f"cells/{slug}"

    # Paths that main changed since the pull request was made would merge differently
    # from what is checked here.
    moved = {c.path for c in git.diff(merge_base, base)}
    stale = [c.path for c in changes if c.path in moved]
    if stale:
        return "rejected", [f"{p}: was changed in the database after this pull request was made; "
                            "update your copy and submit again" for p in stale]

    # The cell folder after the merge: main plus the changes of the pull request.
    main_entries = {p[len(folder) + 1:]: e for p, e in git.ls_tree(base, folder).items()}
    main_files = git_files(git, main_entries)
    after = dict(main_entries)
    for c in changes:
        rel = c.path[len(folder) + 1:]
        if c.status == "D":
            after.pop(rel, None)
        else:
            after[rel] = (c.new_mode, "blob", c.new_sha)
    after_files = git_files(git, after)

    # Rule 6: ownership.
    owner = owner_of(main_files) if main_entries else None
    touched = [c.path[len(folder) + 1:] for c in changes]
    for rel in touched:
        kind = classify(rel)
        if kind[0] == "program" and kind[1] != login:
            problems.append(f"{folder}/{rel}: you can only add, change or delete your own programs "
                            f"(file names starting with {login}--)")
    touches_cell = any(classify(r)[0] in ("cell", "photo") for r in touched)
    if main_entries and touches_cell and owner != login:
        problems.append(f"{folder}: only the submitter of this cell can change cell.json "
                        "or the photos")
    if not after:
        if owner != login:
            problems.append(f"{folder}: only the submitter of this cell can delete it")
        kinds = [classify(r) for r in main_entries]
        others = sorted({k[1] for k in kinds if k and k[0] == "program" and k[1] != login})
        if others:
            problems.append(f"{folder}: cannot be deleted, it has programs by others "
                            f"({', '.join(others[:5])})")
        if problems:
            return "rejected", problems
        return "ok", [f"OK: {folder} deleted"]

    # Rules 2 to 5: the whole cell after the merge.
    cell_problems_found, data = check_cell(slug, after_files)
    problems += cell_problems_found
    if data:
        submitted_by = data["cell"]["submitted_by"]
        if not main_entries and submitted_by != login:
            problems.append(f"{folder}/cell.json: submitted_by must be your GitHub login ({login})")
        if main_entries and owner is not None and submitted_by != owner:
            problems.append(f"{folder}/cell.json: submitted_by cannot be changed")
    if problems:
        return "rejected", problems
    return "ok", [f"OK: {folder}"]


def _unique(lines):
    seen = set()
    out = []
    for line in lines:
        if line not in seen:
            seen.add(line)
            out.append(line)
    return out


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # exit 3, not 2: 2 means SKIP
        self.print_usage(sys.stderr)
        print(f"ERROR: {message}", file=sys.stderr)
        sys.exit(3)


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except AttributeError:
        pass
    ap = _Parser(description="Check a pull request to the cell database.")
    ap.add_argument("--repo", required=True)
    ap.add_argument("--base", required=True, help="commit SHA of main")
    ap.add_argument("--head", required=True, help="commit SHA of the pull request")
    ap.add_argument("--author", required=True, help="GitHub login of the pull request author")
    args = ap.parse_args(argv)
    try:
        status, lines = check_pull_request(Git(args.repo), args.base, args.head, args.author)
    except GitError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 3
    except Exception:  # never let a crash look like a rejection
        traceback.print_exc()
        return 3
    if status == "rejected":
        lines = _unique(lines)
        if len(lines) > MAX_REASONS:
            lines = lines[:MAX_REASONS] + [f"... and {len(lines) - MAX_REASONS} more problems"]
        for line in lines:
            print("REJECTED: " + line)
        return 1
    if status == "skip":
        print("SKIP: " + lines[0])
        return 2
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
