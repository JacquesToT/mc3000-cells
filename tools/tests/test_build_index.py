"""Tests for build_index.py.

Run from the repository root: python3 -m unittest discover -s tools/tests -v
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(TOOLS, "build_index.py")
sys.path.insert(0, TOOLS)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_index  # noqa: E402
import validate  # noqa: E402
from test_validate import JPEG, PNG, GIF, cell_json, program_file  # noqa: E402


class BuildIndexTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = tmp.name
        os.makedirs(os.path.join(self.repo, "cells"))
        self.write("cells/.gitkeep", b"")

    def write(self, rel, data):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(data)

    def add_cell(self, slug, owner="alice", photos=("1.jpg",), programs=None, **over):
        self.write(f"cells/{slug}/cell.json", cell_json(submitted_by=owner, **over))
        for name in photos:
            self.write(f"cells/{slug}/photos/{name}", PNG if name.endswith(".png") else JPEG)
        for name in programs if programs is not None else (f"{owner}--charge",):
            self.write(f"cells/{slug}/programs/{name}.json", program_file())

    def build(self):
        p = subprocess.run([sys.executable, "-I", BUILD, "--repo", self.repo],
                           capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(p.returncode, 0, p.stderr)
        with open(os.path.join(self.repo, "index.json"), "rb") as fh:
            data = fh.read()
        return data, p.stderr

    def test_empty(self):
        data, _ = self.build()
        self.assertEqual(json.loads(data), {"version": 1, "cells": []})
        self.assertTrue(data.endswith(b"\n"))

    def test_missing_cells_folder(self):
        os.remove(os.path.join(self.repo, "cells/.gitkeep"))
        os.rmdir(os.path.join(self.repo, "cells"))
        data, _ = self.build()
        self.assertEqual(json.loads(data), {"version": 1, "cells": []})

    def test_layout_and_order(self):
        self.add_cell("zeta", owner="bob", programs=("bob--b",))
        self.add_cell("alpha", photos=("2.png", "1.jpg"), programs=("carol--z", "alice--a"))
        index = json.loads(self.build()[0])
        self.assertEqual([c["slug"] for c in index["cells"]], ["alpha", "zeta"])
        a = index["cells"][0]
        self.assertEqual(list(a), ["slug", "brand", "model", "size", "batt_type", "capacity_mah",
                                   "note", "submitted_by", "photos", "programs"])
        self.assertEqual(a["photos"], ["photos/1.jpg", "photos/2.png"])
        self.assertEqual([(p["file"], p["by"]) for p in a["programs"]],
                         [("alice--a.json", "alice"), ("carol--z.json", "carol")])
        prog = a["programs"][0]
        self.assertEqual(list(prog), ["file", "by", "name", "note", "program"])
        self.assertEqual(list(prog["program"]), list(validate.PROGRAM_FIELDS))
        self.assertEqual(prog["name"], "Charge 0.5C")
        self.assertEqual(a["submitted_by"], "alice")
        self.assertEqual(a["batt_type"], 6)

    def test_same_input_same_bytes(self):
        self.add_cell("b")
        self.add_cell("a", photos=("1.jpg", "3.png"))
        first = self.build()[0]
        self.assertEqual(self.build()[0], first)
        # Same values with keys in another order and other whitespace: same bytes.
        for slug in ("a", "b"):
            path = f"cells/{slug}/programs/alice--charge.json"
            d = json.loads(program_file())
            d["program"] = dict(reversed(list(d["program"].items())))
            self.write(path, json.dumps(dict(reversed(list(d.items()))), indent=4).encode())
        self.assertEqual(self.build()[0], first)

    def test_unicode_kept_as_utf8(self):
        self.add_cell("ansmann", brand="Ånsmann")
        data = self.build()[0]
        self.assertIn("Ånsmann".encode("utf-8"), data)

    def test_invalid_cells_are_left_out(self):
        self.add_cell("good")
        self.add_cell("bad-photo")
        self.write("cells/bad-photo/photos/1.jpg", GIF)
        self.add_cell("no-program", programs=())
        self.add_cell("Bad_Slug")
        self.add_cell("limits")
        self.write("cells/limits/programs/alice--charge.json", program_file(charge_end_v=4200))
        self.add_cell("extra-file")
        self.write("cells/extra-file/run.sh", b"#!/bin/sh\n")
        data, err = self.build()
        self.assertEqual([c["slug"] for c in json.loads(data)["cells"]], ["good"])
        for slug in ("bad-photo", "no-program", "Bad_Slug", "limits", "extra-file"):
            self.assertIn(f"cells/{slug}", err)

    def test_incomplete_cell_folder_is_skipped(self):
        # E.g. the submitter deleted the cell while someone else's program was merged.
        self.add_cell("good")
        self.write("cells/orphan/programs/bob--x.json", program_file())
        data, err = self.build()
        self.assertEqual([c["slug"] for c in json.loads(data)["cells"]], ["good"])
        self.assertIn("cells/orphan/cell.json is missing", err)

    def test_symlinks_are_not_followed(self):
        self.add_cell("good")
        self.add_cell("link", photos=())
        os.makedirs(os.path.join(self.repo, "cells/link/photos"))
        os.symlink(os.path.join(self.repo, "cells/good/photos/1.jpg"),
                   os.path.join(self.repo, "cells/link/photos/1.jpg"))
        os.symlink(os.path.join(self.repo, "cells/good"), os.path.join(self.repo, "cells/linked"))
        index = json.loads(self.build()[0])
        self.assertEqual([c["slug"] for c in index["cells"]], ["good"])

    def test_nested_folders_are_rejected(self):
        self.add_cell("nested")
        self.write("cells/nested/photos/sub/1.jpg", JPEG)
        self.add_cell("other-folder")
        self.write("cells/other-folder/extra/x.json", b"{}")
        index = json.loads(self.build()[0])
        self.assertEqual(index["cells"], [])

    def test_build_function(self):
        self.add_cell("a")
        index, warnings = build_index.build(self.repo)
        self.assertEqual(warnings, [])
        self.assertEqual(build_index.render(index), self.build()[0])


if __name__ == "__main__":
    unittest.main()
