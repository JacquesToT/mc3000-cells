"""Tests for validate.py on temporary git repositories.

Run from the repository root: python3 -m unittest discover -s tools/tests -v
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VALIDATE = os.path.join(TOOLS, "validate.py")
sys.path.insert(0, TOOLS)
import validate  # noqa: E402

GIT_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
GIT_ENV.update(
    GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
    GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.com",
    GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.com",
    GIT_AUTHOR_DATE="2026-12-15T12:00:00Z", GIT_COMMITTER_DATE="2026-12-15T12:00:00Z",
)

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 200
PNG = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 200
GIF = b"GIF89a" + b"\x00" * 200


def program(**over):
    """A valid Eneloop (type 6) program."""
    p = {
        "batt_type": 6, "capacity": 2000, "mode": 0, "charge_current": 1000,
        "discharge_current": 500, "discharge_end_v": 900, "charge_end_v": 1650,
        "charge_end_current": 100, "discharge_end_current": 250, "cycle_count": 1,
        "rest_min": 10, "d_rest_min": 10, "cycle_mode": 0, "peak_sense_mv": 5,
        "trickle_ma": 0, "restart_v": 1350, "cut_temp_c": 45, "cut_time_min": 600,
    }
    p.update(over)
    return p


def program_file(name="Charge 0.5C", note="", **over):
    return json.dumps({"name": name, "note": note, "program": program(**over)}).encode()


def cell_json(**over):
    c = {
        "brand": "Panasonic", "model": "eneloop BK-3MCDE", "size": "AA", "batt_type": 6,
        "capacity_mah": 2000, "note": "", "submitted_by": "alice",
    }
    c.update(over)
    return json.dumps(c).encode()


def cell(slug="eneloop", owner="alice", photos=("1.jpg",), programs=None, **over):
    """Files of a complete cell."""
    programs = programs if programs is not None else (f"{owner}--charge",)
    files = {f"cells/{slug}/cell.json": cell_json(submitted_by=owner, **over)}
    for name in photos:
        files[f"cells/{slug}/photos/{name}"] = PNG if name.endswith(".png") else JPEG
    for name in programs:
        files[f"cells/{slug}/programs/{name}.json"] = program_file()
    return files


def nest(files):
    """{"a/b": x} -> {"a": {"b": x}}"""
    root = {}
    for path, val in files.items():
        node = root
        parts = path.split("/")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = val
    return root


class Repo:
    """A bare repository in which commits are built from dicts with git plumbing."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "repo.git")
        self.git("init", "--quiet", "--bare", "--template=", self.path, cwd=tmp.name)
        self.blobs = {}

    def git(self, *args, stdin=None, cwd=None):
        cmd = ["git", *args] if cwd else ["git", "-C", self.path, *args]
        p = subprocess.run(cmd, input=stdin, capture_output=True, env=GIT_ENV, cwd=cwd)
        if p.returncode:
            raise AssertionError(f"git {args[0]}: {p.stderr.decode(errors='replace')}")
        return p.stdout.decode().strip()

    def _tree(self, node):
        recs = []
        for name, val in node.items():
            if isinstance(val, dict):
                recs.append(f"040000 tree {self._tree(val)}\t{name}")
                continue
            mode, content = val if isinstance(val, tuple) else ("100644", val)
            if mode == "160000":
                recs.append(f"160000 commit {content}\t{name}")
            else:
                sha = self.blobs.get(content)
                if sha is None:
                    sha = self.git("hash-object", "-w", "--stdin", stdin=content)
                    self.blobs[content] = sha
                recs.append(f"{mode} blob {sha}\t{name}")
        data = "".join(r + "\0" for r in recs).encode("utf-8", "surrogateescape")
        return self.git("mktree", "-z", "--missing", stdin=data)

    def commit(self, files, parent=None):
        """files: {path: bytes | (mode, bytes) | ("160000", sha)}; names are not checked,
        so paths may hold "..", control characters and so on."""
        args = ["commit-tree", self._tree(nest(files)), "-m", "test"]
        if parent:
            args += ["-p", parent]
        return self.git(*args)


def apply(files, changes):
    out = dict(files)
    for path, val in changes.items():
        if val is None:
            out.pop(path, None)
        else:
            out[path] = val
    return out


BASE_FILES = {
    "README.md": b"Cell database\n",
    "index.json": b'{"version":1,"cells":[]}\n',
    "tools/validate.py": b"# validator\n",
    "cells/.gitkeep": b"",
}


class Case(unittest.TestCase):
    def run_validate(self, repo, base, head, author="alice"):
        p = subprocess.run(
            [sys.executable, "-I", VALIDATE, "--repo=" + repo.path, "--base=" + base,
             "--head=" + head, "--author=" + author],
            capture_output=True, text=True, encoding="utf-8",
        )
        return p.returncode, p.stdout, p.stderr

    def scenario(self, main, changes, author="alice", main_after=None):
        """main: files of cells on main; changes: {path: content or None} in the pull
        request; main_after: changes on main made after the pull request branched off."""
        repo = Repo(self)
        files = apply(BASE_FILES, main)
        base = repo.commit(files)
        head = repo.commit(apply(files, changes), parent=base)
        if main_after is not None:
            base = repo.commit(apply(files, main_after), parent=base)
        return self.run_validate(repo, base, head, author)

    def assertAccepted(self, result):
        code, out, err = result
        self.assertEqual(code, 0, f"expected accepted, got {code}\n{out}{err}")
        self.assertNotIn("REJECTED", out)

    def assertRejected(self, result, *fragments):
        code, out, err = result
        self.assertEqual(code, 1, f"expected rejected, got {code}\n{out}{err}")
        lines = out.splitlines()
        self.assertTrue(lines)
        for line in lines:
            self.assertTrue(line.startswith("REJECTED: "), line)
        for f in fragments:
            self.assertIn(f, out)
        return out

    def assertSkipped(self, result):
        code, out, err = result
        self.assertEqual(code, 2, f"expected skip, got {code}\n{out}{err}")
        lines = out.splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("SKIP: "))


class AcceptTests(Case):
    def test_new_cell(self):
        self.assertAccepted(self.scenario({}, cell()))

    def test_new_cell_with_five_photos_jpg_and_png(self):
        photos = ("1.jpg", "2.png", "3.jpg", "4.png", "5.jpg")
        self.assertAccepted(self.scenario({}, cell(photos=photos)))

    def test_photo_numbers_need_not_follow_on(self):
        self.assertAccepted(self.scenario({}, cell(photos=("3.png",))))

    def test_other_user_adds_program(self):
        change = {"cells/eneloop/programs/bob--discharge.json": program_file(mode=3)}
        self.assertAccepted(self.scenario(cell(), change, author="bob"))

    def test_owner_edits_cell_json(self):
        change = {"cells/eneloop/cell.json": cell_json(note="Bought 2024")}
        self.assertAccepted(self.scenario(cell(), change))

    def test_owner_adds_and_removes_photos(self):
        main = cell(photos=("1.jpg", "2.jpg"))
        change = {"cells/eneloop/photos/2.jpg": None, "cells/eneloop/photos/3.png": PNG}
        self.assertAccepted(self.scenario(main, change))

    def test_user_edits_own_program(self):
        main = apply(cell(), {"cells/eneloop/programs/bob--x.json": program_file()})
        change = {"cells/eneloop/programs/bob--x.json": program_file(charge_current=500)}
        self.assertAccepted(self.scenario(main, change, author="bob"))

    def test_user_deletes_own_program(self):
        main = apply(cell(), {"cells/eneloop/programs/bob--x.json": program_file()})
        change = {"cells/eneloop/programs/bob--x.json": None}
        self.assertAccepted(self.scenario(main, change, author="bob"))

    def test_user_renames_own_program(self):
        main = apply(cell(), {"cells/eneloop/programs/bob--x.json": program_file()})
        change = {"cells/eneloop/programs/bob--x.json": None,
                  "cells/eneloop/programs/bob--y.json": program_file()}
        self.assertAccepted(self.scenario(main, change, author="bob"))

    def test_owner_deletes_whole_cell(self):
        main = cell(programs=("alice--a", "alice--b"))
        change = {p: None for p in main}
        self.assertAccepted(self.scenario(main, change))

    def test_author_login_with_capitals(self):
        self.assertAccepted(self.scenario({}, cell(), author="Alice"))

    def test_branch_behind_main(self):
        # main moved on (another cell, index.json) after the branch was made.
        later = apply(cell(slug="other", owner="carol"), {"index.json": b'{"version":1}\n'})
        self.assertAccepted(self.scenario({}, cell(), main_after=later))

    def test_cell_next_to_similar_slug(self):
        # cells/ab/ on main must not be read as part of cells/a/.
        main = cell(slug="ab", owner="bob")
        self.assertAccepted(self.scenario(main, cell(slug="a")))

    def test_files_at_size_limits(self):
        files = cell()
        files["cells/eneloop/photos/1.jpg"] = JPEG.ljust(validate.MAX_PHOTO_BYTES, b"\0")
        files["cells/eneloop/cell.json"] = cell_json().ljust(validate.MAX_JSON_BYTES, b" ")
        self.assertAccepted(self.scenario({}, files))

    def test_unicode_text(self):
        files = cell(brand="Ånsmann", model="maxE 2100 ✓", note="Gekocht bij de Kruidvat")
        self.assertAccepted(self.scenario({}, files))


class SkipTests(Case):
    def test_readme(self):
        self.assertSkipped(self.scenario({}, {"README.md": b"changed\n"}))

    def test_workflow(self):
        self.assertSkipped(self.scenario({}, {".github/workflows/submit.yml": b"x: 1\n"}))

    def test_tools(self):
        self.assertSkipped(self.scenario({}, {"tools/validate.py": b"import os\n"}))

    def test_index(self):
        self.assertSkipped(self.scenario({}, {"index.json": b"{}\n"}))

    def test_cell_plus_outside_file(self):
        self.assertSkipped(self.scenario({}, apply(cell(), {"tools/x.py": b"x\n"})))

    def test_capital_cells_folder(self):
        files = {p.replace("cells/", "Cells/", 1): v for p, v in cell().items()}
        self.assertSkipped(self.scenario({}, files))

    def test_skip_line_is_sanitised(self):
        code, out, _ = self.scenario({}, {"@octocat `x` [a](b).md": b"x"})
        self.assertEqual(code, 2)
        for ch in "@`[]()":
            self.assertNotIn(ch, out)


class PathTests(Case):
    """Rule 1: one cell folder, allowed names, plain files only."""

    def rejected_name(self, path, content=b"{}"):
        out = self.assertRejected(self.scenario({}, apply(cell(), {path: content})))
        return out

    def test_file_directly_in_cells(self):
        self.rejected_name("cells/evil.json")

    def test_gitkeep(self):
        self.assertRejected(self.scenario({}, {"cells/.gitkeep": None}))

    def test_unknown_names(self):
        for name in ("readme.md", "photos/6.jpg", "photos/0.jpg", "photos/1.jpeg",
                     "photos/1.JPG", "photos/10.jpg", "photos/sub/1.jpg", "Cell.json",
                     "cell.json.bak", "programs/alice-x.json", "programs/alice--X.json",
                     "programs/alice--x.json.json", "programs/alice---x.json",
                     "programs/alice--x-.json", "programs/--x.json", "programs/alice--.json",
                     "programs/alice--" + "x" * 41 + ".json", "programs/" + "a" * 40 + "--x.json",
                     ".git/config", ".gitattributes", "photos/2.jpg/x"):
            with self.subTest(name=name):
                out = self.rejected_name("cells/eneloop/" + name)
                self.assertIn("not allowed", out)

    def test_program_name_at_limits(self):
        files = cell(programs=("alice--" + "x" * 40,))
        self.assertAccepted(self.scenario({}, files))

    def test_bad_slugs(self):
        for slug in ("Eneloop", "ene_loop", "-x", "x-", "a--b", "a" * 65, "ene loop", "é"):
            with self.subTest(slug=slug):
                self.assertRejected(self.scenario({}, cell(slug=slug)), "inside a cell folder")

    def test_slug_at_limit(self):
        self.assertAccepted(self.scenario({}, cell(slug="a" * 64)))

    def test_two_cells(self):
        files = apply(cell(slug="a"), cell(slug="b"))
        self.assertRejected(self.scenario({}, files), "only one cell")

    def test_moving_a_cell_is_two_cells(self):
        main = cell(slug="a")
        change = apply({p: None for p in main}, cell(slug="b"))
        self.assertRejected(self.scenario(main, change), "only one cell")

    def test_dot_dot_components(self):
        for path in ("cells/../README.md", "cells/eneloop/../other/cell.json",
                     "cells/eneloop/photos/../cell.json", "cells/./cell.json"):
            with self.subTest(path=path):
                self.assertRejected(self.scenario({}, apply(cell(), {path: b"{}"})))

    def test_symlink_photo(self):
        files = apply(cell(), {"cells/eneloop/photos/1.jpg": ("120000", b"../../../README.md")})
        self.assertRejected(self.scenario({}, files), "plain file")

    def test_symlink_cell_json(self):
        files = apply(cell(), {"cells/eneloop/cell.json": ("120000", b"/etc/passwd")})
        self.assertRejected(self.scenario({}, files), "plain file")

    def test_submodule(self):
        sha = "1" * 40
        files = apply(cell(), {"cells/eneloop/programs/alice--sub.json": ("160000", sha)})
        self.assertRejected(self.scenario({}, files), "plain file")

    def test_executable(self):
        files = apply(cell(), {"cells/eneloop/photos/1.jpg": ("100755", JPEG)})
        self.assertRejected(self.scenario({}, files), "plain file")

    def test_own_program_becomes_symlink(self):
        change = {"cells/eneloop/programs/alice--charge.json": ("120000", b"../cell.json")}
        self.assertRejected(self.scenario(cell(), change), "plain file")

    def test_unicode_and_control_characters_in_names(self):
        for name in ("photos/１.jpg", "cell.json\n", "cell‮.json", "cell.json​",
                     "programs/alice--x\x00y.json".replace("\x00", "\x01"),
                     "programs/аlice--x.json"):
            with self.subTest(name=repr(name)):
                code, out, err = self.scenario({}, apply(cell(), {"cells/eneloop/" + name: JPEG}))
                self.assertEqual(code, 1, out + err)
                for line in out.splitlines():
                    self.assertTrue(line.startswith("REJECTED: "), repr(line))
                    self.assertTrue(line.isascii(), repr(line))

    def test_rejection_lines_are_sanitised(self):
        path = "cells/eneloop/@octocat `rm -rf` [x](e)\r\nREJECTED: fake.md"
        code, out, _ = self.scenario({}, apply(cell(), {path: b"x"}))
        self.assertEqual(code, 1)
        self.assertEqual(out.count("REJECTED: "), len(out.splitlines()))
        self.assertNotIn("REJECTED: fake", out)
        for ch in "@`[]()\r":
            self.assertNotIn(ch, out)


class CompletenessTests(Case):
    """Rule 2: after the change the cell is complete, or gone."""

    def test_new_cell_without_photo(self):
        self.assertRejected(self.scenario({}, cell(photos=())), "at least 1 photo")

    def test_new_cell_without_program(self):
        self.assertRejected(self.scenario({}, cell(programs=())), "at least 1 program")

    def test_new_cell_without_cell_json(self):
        files = cell()
        del files["cells/eneloop/cell.json"]
        self.assertRejected(self.scenario({}, files), "cell.json is missing")

    def test_owner_deletes_last_photo(self):
        change = {"cells/eneloop/photos/1.jpg": None}
        self.assertRejected(self.scenario(cell(), change), "at least 1 photo")

    def test_owner_deletes_cell_json_only(self):
        change = {"cells/eneloop/cell.json": None}
        self.assertRejected(self.scenario(cell(), change), "cell.json is missing")

    def test_last_program_deleted(self):
        change = {"cells/eneloop/programs/alice--charge.json": None}
        self.assertRejected(self.scenario(cell(), change), "at least 1 program")

    def test_two_photos_with_the_same_number(self):
        self.assertRejected(self.scenario({}, cell(photos=("1.jpg", "1.png"))), "photo number 1")


class PhotoTests(Case):
    """Rule 3: JPEG or PNG by first bytes and extension, at most 600 KiB."""

    def photo(self, name, data):
        files = cell(photos=())
        files["cells/eneloop/photos/" + name] = data
        return self.scenario({}, files)

    def test_too_big(self):
        data = JPEG.ljust(validate.MAX_PHOTO_BYTES + 1, b"\0")
        self.assertRejected(self.photo("1.jpg", data), "at most 614400")

    def test_png_bytes_as_jpg(self):
        self.assertRejected(self.photo("1.jpg", PNG), "not a JPEG")

    def test_jpg_bytes_as_png(self):
        self.assertRejected(self.photo("1.png", JPEG), "not a PNG")

    def test_other_bytes(self):
        for data in (GIF, b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"", b"\xff\xd8",
                     b"#!/bin/sh\nrm -rf /\n"):
            with self.subTest(data=data[:10]):
                self.assertRejected(self.photo("1.jpg", data))

    def test_existing_bad_photo_on_main_blocks_changes(self):
        # Everything in the cell is checked after the change, also what was already there.
        main = apply(cell(), {"cells/eneloop/photos/2.jpg": GIF})
        change = {"cells/eneloop/programs/bob--x.json": program_file()}
        self.assertRejected(self.scenario(main, change, author="bob"), "photos/2.jpg")


class JsonTests(Case):
    """Rule 4: JSON at most 8 KiB, known fields only, right types."""

    def bad_cell(self, data, *fragments):
        files = apply(cell(), {"cells/eneloop/cell.json": data})
        return self.assertRejected(self.scenario({}, files), *fragments)

    def bad_program(self, data, *fragments):
        files = apply(cell(), {"cells/eneloop/programs/alice--charge.json": data})
        return self.assertRejected(self.scenario({}, files), *fragments)

    def test_too_big(self):
        self.bad_cell(cell_json().ljust(validate.MAX_JSON_BYTES + 1, b" "), "at most 8192")
        self.bad_program(program_file().ljust(validate.MAX_JSON_BYTES + 1, b" "), "at most 8192")

    def test_unknown_and_missing_fields(self):
        c = json.loads(cell_json())
        c["evil"] = 1
        self.bad_cell(json.dumps(c).encode(), "unknown field evil")
        del c["evil"], c["note"]
        self.bad_cell(json.dumps(c).encode(), "missing field note")

    def test_cell_types(self):
        for over in ({"capacity_mah": "2000"}, {"batt_type": True}, {"batt_type": 6.0},
                     {"batt_type": None}, {"capacity_mah": 2e3}, {"brand": 5},
                     {"submitted_by": ["alice"]}, {"note": None}):
            with self.subTest(over=over):
                self.bad_cell(cell_json(**over))

    def test_cell_values(self):
        for over, frag in (({"size": "9V"}, "size"), ({"size": "aa"}, "size"),
                           ({"size": "AA "}, "size"), ({"batt_type": 10}, "batt_type"),
                           ({"batt_type": -1}, "batt_type"), ({"capacity_mah": 0}, "capacity_mah"),
                           ({"capacity_mah": 50001}, "capacity_mah")):
            with self.subTest(over=over):
                self.bad_cell(cell_json(**over), frag)

    def test_text_lengths(self):
        for over in ({"brand": ""}, {"brand": "   "}, {"brand": "x" * 61}, {"model": ""},
                     {"model": "x" * 61}, {"note": "x" * 301}):
            with self.subTest(over=over):
                self.bad_cell(cell_json(**over))
        self.assertAccepted(self.scenario({}, cell(brand="x" * 60, note="x" * 300)))

    def test_control_and_invisible_characters(self):
        for text in ("a\x07b", "a\tb", "line\nbreak", "a\rb", "evil‮txt.exe",
                     "zero​width", "a b", "\ud800", "private", "bom﻿",
                     "a\x7fb", "a\u0085b"):
            with self.subTest(text=repr(text)):
                self.bad_cell(cell_json(model=text), "control or invisible")
                self.bad_program(program_file(name=text), "control or invisible")

    def test_encoding_and_syntax(self):
        for data in (b"\xff\xfe{}", b"\xef\xbb\xbf" + cell_json(), cell_json() + b"x",
                     b"[1, 2]", b"null", b"", b'{"brand": "a", "brand": "b"}', b"{'a': 1}",
                     cell_json()[:-1] + b', "brand": "x"}', b"\xc3\x28"):
            with self.subTest(data=data[:20]):
                self.bad_cell(data)

    def test_duplicate_fields_and_nan_are_named(self):
        self.bad_cell(cell_json()[:-1] + b', "submitted_by": "bob"}', "duplicate field")
        data = program_file().replace(b'"capacity": 2000', b'"capacity": NaN')
        self.bad_program(data, "NaN or Infinity")

    def test_deep_nesting_does_not_crash(self):
        deep = b'{"brand": ' + b"[" * 3000 + b"]" * 3000 + b"}"
        self.bad_cell(deep)

    def test_nan_and_huge_numbers(self):
        for value in (b"NaN", b"Infinity", b"-Infinity", b"1e400", b"9" * 5000):
            with self.subTest(value=value[:10]):
                data = program_file().replace(b'"capacity": 2000', b'"capacity": ' + value)
                self.bad_program(data)

    def test_submitted_by_in_capitals(self):
        self.bad_cell(cell_json(submitted_by="Alice"), "submitted_by")

    def test_program_file_shape(self):
        good = json.loads(program_file())
        for change in ({"evil": 1}, {"program": None}, {"program": [1]}, {"name": ""},
                       {"name": "x" * 61}, {"note": 3}):
            with self.subTest(change=change):
                d = dict(good)
                d.update(change)
                self.bad_program(json.dumps(d).encode())
        d = dict(good)
        del d["program"]
        self.bad_program(json.dumps(d).encode(), "missing field program")
        d = json.loads(program_file())
        d["program"]["evil"] = 1
        self.bad_program(json.dumps(d).encode(), "unknown field program.evil")
        d = json.loads(program_file())
        del d["program"]["d_rest_min"]
        self.bad_program(json.dumps(d).encode(), "missing field program.d_rest_min")
        for value in (1.0, True, "1000", None):
            with self.subTest(value=value):
                self.bad_program(program_file(charge_current=value), "whole number")


class LimitTests(Case):
    """Rule 5: the charger's limits per battery type (protocol.rs)."""

    def problems(self, t, **over):
        p = program(batt_type=t, **over)
        return validate.program_problems(p, t)

    def defaults(self, t):
        """Values that fit type t (the defaults of protocol.rs)."""
        chg = (4200, 3600, 4350, 1650, 1650, 1900, 1650, 1650, 2850, 4000)[t]
        dchg = (3000, 2900, 3300, 900, 900, 1200, 900, 800, 1800, 2000)[t]
        rst = (4150, 3550, 4250, 1350, 1350, 1600, 1350, 1450, 2700, 3900)[t]
        return {"charge_end_v": chg, "discharge_end_v": dchg, "restart_v": rst}

    def test_defaults_pass_for_every_type(self):
        for t in range(10):
            with self.subTest(t=t):
                self.assertEqual(self.problems(t, **self.defaults(t)), [])

    def test_voltage_bounds_for_every_type(self):
        tables = {
            "charge_end_v": (validate.CHG_VOL_L, validate.CHG_VOL_H),
            "discharge_end_v": (validate.DCHG_VOL_L, validate.DCHG_VOL_H),
            "restart_v": (validate.RST_VOL_L, validate.RST_VOL_H),
        }
        for t in range(10):
            for field, (lo, hi) in tables.items():
                with self.subTest(t=t, field=field):
                    base = self.defaults(t)
                    for ok in (lo[t], hi[t]):
                        self.assertEqual(self.problems(t, **{**base, field: ok}), [])
                    for bad in (lo[t] - 1, hi[t] + 1):
                        out = self.problems(t, **{**base, field: bad})
                        self.assertEqual(len(out), 1, out)
                        self.assertIn(field, out[0])

    def test_storage_voltage_for_li_types(self):
        for t in (0, 1, 2, 8, 9):
            lo, hi = validate.STORE_VOL_L[t], validate.STORE_VOL_H[t]
            with self.subTest(t=t):
                base = {**self.defaults(t), "mode": 2}
                self.assertEqual(self.problems(t, **{**base, "charge_end_v": lo}), [])
                self.assertEqual(self.problems(t, **{**base, "charge_end_v": hi}), [])
                self.assertTrue(self.problems(t, **{**base, "charge_end_v": hi + 1}))
                self.assertTrue(self.problems(t, **{**base, "charge_end_v": lo - 1}))

    def test_na_ion_storage_is_one_value(self):
        base = {**self.defaults(9), "mode": 2}
        self.assertEqual(self.problems(9, **{**base, "charge_end_v": 3100}), [])
        self.assertTrue(self.problems(9, **{**base, "charge_end_v": 3110}))

    def test_li_voltage_on_nimh(self):
        out = self.problems(3, charge_end_v=4200)
        self.assertTrue(any("charge_end_v" in o and "NiMH" in o for o in out), out)

    def test_currents(self):
        for over, ok in (({"charge_current": 50, "charge_end_current": 50}, True),
                         ({"charge_current": 3000}, True),
                         ({"charge_current": 49}, False), ({"charge_current": 3001}, False),
                         ({"discharge_current": 50, "discharge_end_current": 50}, True),
                         ({"discharge_current": 2000}, True),
                         ({"discharge_current": 49}, False), ({"discharge_current": 2001}, False),
                         ({"charge_end_current": 1001}, False),
                         ({"discharge_end_current": 501}, False),
                         ({"charge_end_current": 0, "discharge_end_current": 0}, True)):
            with self.subTest(over=over):
                self.assertEqual(self.problems(6, **over) == [], ok, self.problems(6, **over))

    def test_other_fields(self):
        cases = (
            ({"capacity": 0}, True), ({"capacity": 100}, True), ({"capacity": 50000}, True),
            ({"capacity": 50}, False), ({"capacity": 50001}, False), ({"capacity": -1}, False),
            ({"mode": 4}, True), ({"mode": 5}, False), ({"mode": -1}, False),
            ({"cycle_count": 1}, True), ({"cycle_count": 99}, True),
            ({"cycle_count": 0}, False), ({"cycle_count": 100}, False),
            ({"rest_min": 240, "d_rest_min": 0}, True), ({"rest_min": 241}, False),
            ({"d_rest_min": 241}, False), ({"cycle_mode": 3}, True), ({"cycle_mode": 4}, False),
            ({"peak_sense_mv": 20}, True), ({"peak_sense_mv": 21}, False),
            ({"trickle_ma": 300}, True), ({"trickle_ma": 310}, False),
            ({"restart_v": 0}, True), ({"cut_temp_c": 0}, True), ({"cut_temp_c": 20}, True),
            ({"cut_temp_c": 70}, True), ({"cut_temp_c": 19}, False), ({"cut_temp_c": 71}, False),
            ({"cut_time_min": 0}, True), ({"cut_time_min": 1440}, True),
            ({"cut_time_min": 1441}, False),
        )
        for over, ok in cases:
            with self.subTest(over=over):
                self.assertEqual(self.problems(6, **over) == [], ok, self.problems(6, **over))

    def test_break_in(self):
        self.assertTrue(self.problems(3, mode=2, capacity=0))  # Ni Break-in needs capacity
        self.assertEqual(self.problems(3, mode=2, capacity=2000), [])
        nizn = self.defaults(5)
        self.assertTrue(self.problems(5, mode=2, **nizn))  # no Break-in for NiZn
        li = {**self.defaults(0), "mode": 2, "charge_end_v": 3800}
        self.assertEqual(self.problems(0, capacity=0, **li), [])  # Li storage needs none

    def test_type_out_of_range(self):
        self.assertTrue(validate.program_problems(program(batt_type=10), None))

    def test_program_type_must_match_cell(self):
        files = apply(cell(), {"cells/eneloop/programs/alice--charge.json":
                               program_file(batt_type=3)})
        self.assertRejected(self.scenario({}, files), "does not match the cell")

    def test_out_of_limits_in_pull_request(self):
        files = apply(cell(), {"cells/eneloop/programs/alice--charge.json":
                               program_file(charge_end_v=4200)})
        self.assertRejected(self.scenario({}, files), "charge_end_v is 4200 mV")

    def test_owner_changes_type_under_programs_of_others(self):
        main = apply(cell(), {"cells/eneloop/programs/bob--x.json": program_file()})
        change = {"cells/eneloop/cell.json": cell_json(batt_type=3),
                  "cells/eneloop/programs/alice--charge.json": program_file(batt_type=3)}
        self.assertRejected(self.scenario(main, change), "programs/bob--x.json",
                            "does not match the cell")


class OwnershipTests(Case):
    """Rule 6: who may change what."""

    def test_forged_submitted_by_on_new_cell(self):
        files = cell(owner="bob", programs=("alice--charge",))
        self.assertRejected(self.scenario({}, files), "submitted_by must be your GitHub login")

    def test_non_owner_edits_cell_json(self):
        change = {"cells/eneloop/cell.json": cell_json(note="mine now")}
        self.assertRejected(self.scenario(cell(), change, author="bob"), "only the submitter")

    def test_non_owner_takes_over_cell(self):
        change = {"cells/eneloop/cell.json": cell_json(submitted_by="bob")}
        self.assertRejected(self.scenario(cell(), change, author="bob"), "only the submitter")

    def test_owner_changes_submitted_by(self):
        change = {"cells/eneloop/cell.json": cell_json(submitted_by="bob")}
        self.assertRejected(self.scenario(cell(), change), "cannot be changed")

    def test_non_owner_photos(self):
        for change in ({"cells/eneloop/photos/2.jpg": JPEG},
                       {"cells/eneloop/photos/1.jpg": JPEG + b"x"},
                       {"cells/eneloop/photos/1.jpg": None, "cells/eneloop/photos/2.png": PNG}):
            with self.subTest(change=list(change)):
                self.assertRejected(self.scenario(cell(), change, author="bob"),
                                    "only the submitter")

    def test_someone_elses_program(self):
        p = "cells/eneloop/programs/alice--charge.json"
        for change in ({p: program_file(charge_current=3000)}, {p: None}):
            with self.subTest(deleted=change[p] is None):
                main = apply(cell(), {"cells/eneloop/programs/bob--x.json": program_file()})
                self.assertRejected(self.scenario(main, change, author="bob"),
                                    "your own programs")

    def test_program_under_someone_elses_name(self):
        change = {"cells/eneloop/programs/carol--x.json": program_file()}
        self.assertRejected(self.scenario(cell(), change, author="bob"), "your own programs")

    def test_rename_someone_elses_program_to_own(self):
        change = {"cells/eneloop/programs/alice--charge.json": None,
                  "cells/eneloop/programs/bob--charge.json": program_file()}
        self.assertRejected(self.scenario(cell(), change, author="bob"), "your own programs")

    def test_prefix_tricks(self):
        # bob may not use a name that only starts with his login.
        for name in ("bobby--x", "bob-x--y", "b--ob"):
            with self.subTest(name=name):
                change = {f"cells/eneloop/programs/{name}.json": program_file()}
                self.assertRejected(self.scenario(cell(), change, author="bob"),
                                    "your own programs")

    def test_non_owner_deletes_cell(self):
        main = cell()
        self.assertRejected(self.scenario(main, {p: None for p in main}, author="bob"),
                            "only the submitter of this cell can delete it")

    def test_owner_deletes_cell_with_programs_of_others(self):
        main = apply(cell(), {"cells/eneloop/programs/bob--x.json": program_file()})
        change = {p: None for p in main if "bob--" not in p}
        self.assertRejected(self.scenario(main, change), "cell.json is missing")
        change = {p: None for p in main}
        self.assertRejected(self.scenario(main, change), "programs by others", "your own programs")

    def test_owner_deletes_cell_after_someone_added_a_program(self):
        # The branch was made before bob's program was merged.
        main = cell()
        later = {"cells/eneloop/programs/bob--x.json": program_file()}
        self.assertRejected(self.scenario(main, {p: None for p in main}, main_after=later))

    def test_unusable_logins(self):
        for author in ("dependabot[bot]", "al ice", "-alice", "alice-", "a--b", "a" * 40, "",
                       "alıce", "Kate", "alice\n"):
            with self.subTest(author=repr(author)):
                self.assertRejected(self.scenario({}, cell(), author=author),
                                    "cannot submit")


class HistoryTests(Case):
    def test_same_file_changed_on_main_since_branch(self):
        main = cell()
        later = {"cells/eneloop/programs/alice--charge.json": program_file(charge_current=800)}
        change = {"cells/eneloop/programs/alice--charge.json": program_file(charge_current=900)}
        self.assertRejected(self.scenario(main, change, main_after=later),
                            "changed in the database after")

    def test_cell_moved_on_main(self):
        # Main moved cells/a to cells/b; a program added to cells/a must not slip in.
        main = cell(slug="a")
        later = apply({p: None for p in main}, cell(slug="b"))
        change = {"cells/a/programs/bob--x.json": program_file()}
        self.assertRejected(self.scenario(main, change, author="bob", main_after=later))

    def test_nothing_changed(self):
        repo = Repo(self)
        base = repo.commit(apply(BASE_FILES, cell()))
        self.assertRejected(self.run_validate(repo, base, base), "changes nothing")

    def test_no_common_history(self):
        repo = Repo(self)
        base = repo.commit(BASE_FILES)
        head = repo.commit(apply(BASE_FILES, cell()))
        self.assertRejected(self.run_validate(repo, base, head), "no history in common")

    def test_main_merged_into_branch(self):
        repo = Repo(self)
        base0 = repo.commit(BASE_FILES)
        pr1 = repo.commit(apply(BASE_FILES, cell()), parent=base0)
        other = cell(slug="other", owner="carol")
        main1 = repo.commit(apply(BASE_FILES, other), parent=base0)
        tree = repo._tree(nest(apply(apply(BASE_FILES, cell()), other)))
        head = repo.git("commit-tree", tree, "-p", pr1, "-p", main1, "-m", "merge")
        self.assertAccepted(self.run_validate(repo, main1, head))


class CliTests(Case):
    def setUp(self):
        self.repo = Repo(self)
        self.base = self.repo.commit(BASE_FILES)
        self.head = self.repo.commit(apply(BASE_FILES, cell()), parent=self.base)

    def test_bad_sha_is_an_error_not_a_skip(self):
        for base in ("main", "HEAD", self.base[:12], self.base.upper(), "--output=/tmp/x",
                     self.base + "\n"):
            with self.subTest(base=base):
                code, out, _ = self.run_validate(self.repo, base, self.head)
                self.assertEqual(code, 3)
                self.assertEqual(out, "")

    def test_unknown_commit(self):
        code, out, _ = self.run_validate(self.repo, "0" * 40, self.head)
        self.assertEqual((code, out), (3, ""))

    def test_missing_argument_is_exit_3(self):
        p = subprocess.run([sys.executable, "-I", VALIDATE, "--repo", self.repo.path],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 3)
        self.assertEqual(p.stdout, "")

    def test_not_a_repository(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = subprocess.run([sys.executable, "-I", VALIDATE, "--repo", tmp.name, "--base",
                            self.base, "--head", self.head, "--author", "alice"],
                           capture_output=True, text=True)
        self.assertEqual((p.returncode, p.stdout), (3, ""))

    def test_accepted_output(self):
        code, out, _ = self.run_validate(self.repo, self.base, self.head)
        self.assertEqual((code, out), (0, "OK: cells/eneloop\n"))

    def test_many_problems_are_capped(self):
        files = apply(BASE_FILES, {f"cells/eneloop/bad{i}.txt": b"x" for i in range(40)})
        head = self.repo.commit(files, parent=self.base)
        out = self.assertRejected(self.run_validate(self.repo, self.base, head))
        lines = out.splitlines()
        self.assertEqual(len(lines), validate.MAX_REASONS + 1)
        self.assertIn("more problems", lines[-1])

    def test_too_many_files(self):
        programs = tuple(f"alice--p{i}" for i in range(validate.MAX_CHANGED_FILES))
        head = self.repo.commit(apply(BASE_FILES, cell(programs=programs)), parent=self.base)
        out = self.assertRejected(self.run_validate(self.repo, self.base, head), "at most 50")
        self.assertEqual(len(out.splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
