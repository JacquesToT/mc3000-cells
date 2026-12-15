# MC3000 cell database

An open database of battery cells with charge programs for the **SkyRC MC3000** charger,
filled by users of [MC3000 Monitor](https://github.com/JacquesToT/mc3000-monitor). Each
cell has 1 to 5 photos and one or more programs. The app downloads the database in its
*Database* tab; no account is needed for that.

> **Warning.** Everything here is added by users and is not checked by a person. An
> automatic check makes sure that the files are well-formed, that every program stays
> within what the charger allows for its battery type, and that the battery type matches
> the cell. It does **not** check whether a program suits that particular cell, or what is
> on the photos. Always compare a program with the label of your cell before you use it.
> Charging a cell with the wrong settings can make it overheat, leak or catch fire.

Found something wrong or dangerous? Use *Report* in the app, or open an issue here.

> Unofficial. This project is not affiliated with or endorsed by SkyRC.

## Layout

```
cells/<slug>/cell.json
cells/<slug>/photos/<n>.jpg | <n>.png      n = 1..5
cells/<slug>/programs/<login>--<name>.json
index.json                                 generated, do not edit by hand
tools/validate.py  tools/build_index.py  tools/tests/
.github/workflows/submit.yml
```

- `slug`: lower-case letters, digits and single dashes (`[a-z0-9]+(-[a-z0-9]+)*`), at
  most 64 characters, made from brand and model.
- `login`: the GitHub login of whoever added the program, in lower case.
- `name`: same characters as a slug, at most 40.

`cell.json`:

```json
{ "brand": "Panasonic", "model": "eneloop BK-3MCDE", "size": "AA",
  "batt_type": 6, "capacity_mah": 2000, "note": "", "submitted_by": "jacquestot" }
```

| Field | Rule |
|---|---|
| `brand`, `model` | text, 1 to 60 characters, not blank |
| `size` | one of `AAAA`, `AAA`, `AA`, `C`, `D`, `10440`, `14500`, `16340`, `18350`, `18650`, `21700`, `26650`, `other` |
| `batt_type` | 0 to 9: LiIon, LiFe, LiIo4.35, NiMH, NiCd, NiZn, Eneloop, RAM, LTO, Na-ion |
| `capacity_mah` | whole number, 1 to 50000 |
| `note` | text, 0 to 300 characters |
| `submitted_by` | GitHub login of the submitter, lower case |

Text may not contain control or invisible characters (Unicode categories Cc, Cf, Cs, Co,
Cn, Zl, Zp), so also no tabs or line breaks.

A program file:

```json
{ "name": "Charge 0.5C", "note": "",
  "program": { "batt_type": 6, "capacity": 2000, "mode": 0, "charge_current": 1000,
               "discharge_current": 500, "discharge_end_v": 900, "charge_end_v": 1650,
               "charge_end_current": 100, "discharge_end_current": 250, "cycle_count": 1,
               "rest_min": 10, "d_rest_min": 10, "cycle_mode": 0, "peak_sense_mv": 5,
               "trickle_ma": 0, "restart_v": 1350, "cut_temp_c": 45, "cut_time_min": 600 } }
```

`name` is 1 to 60 characters, `note` 0 to 300. `program` has exactly the fields of a
program in MC3000 Monitor, all whole numbers in the charger's own units (mA, mV, mAh,
minutes, °C).

`index.json` lists every cell with its photos and programs. It is rebuilt by
`tools/build_index.py` after each accepted submission:

```json
{ "version": 1, "cells": [ { "slug": "...", "brand": "...", "model": "...", "size": "...",
  "batt_type": 6, "capacity_mah": 2000, "note": "", "submitted_by": "...",
  "photos": ["photos/1.jpg"],
  "programs": [ { "file": "jacquestot--charge-0-5c.json", "by": "jacquestot",
                  "name": "...", "note": "", "program": { ... } } ] } ] }
```

## Submitting

Use MC3000 Monitor: right-click a program in the library and choose *Share to
database…*. The app signs in with GitHub, makes a fork of this repository, and opens a
pull request with one commit. A workflow checks it straight away:

- passes: the pull request is merged and `index.json` is rebuilt;
- fails: the pull request is closed with a comment that has one `REJECTED: …` line per
  reason;
- changes anything outside `cells/`: nothing is merged; the maintainer looks at it.

You can also open such a pull request by hand; the same rules apply.

## Rules

A pull request is accepted when all of these hold:

1. All changed paths are inside one folder `cells/<slug>/` and have an allowed name.
   Only plain files: no symlinks, submodules or executables. At most 50 changed files.
2. Afterwards the cell is complete: a valid `cell.json`, 1 to 5 photos and at least one
   program. Or the whole cell is deleted.
3. Photos are JPEG or PNG, by both their first bytes and their extension, at most
   614400 bytes (600 KiB) each.
4. JSON files are UTF-8, at most 8192 bytes, have exactly the fields above with the right
   types, and no duplicate fields, NaN or Infinity.
5. Every program stays within the charger's limits for its battery type, and its
   `batt_type` is the cell's `batt_type`. The limits are those of MC3000 Monitor
   (`src/protocol.rs`): charge current 50–3000 mA, discharge current 50–2000 mA,
   charge end voltage (storage voltage for Li types in Storage mode), discharge end voltage
   and restart voltage (0 = off) per battery type, capacity 0 (off) or 100–50000 mAh,
   cycle count 1–99, rest times 0–240 min, peak sense 0–20 mV, trickle 0–300 mA, cut
   temperature 0 (off) or 20–70 °C, cut time 0–1440 min. Break-in needs a capacity and is
   not available for NiZn.
6. Ownership, by the GitHub login of the pull request's author (in lower case):
   - a new cell has `submitted_by` set to the author;
   - `cell.json` and the photos of an existing cell can only be changed or deleted by its
     submitter, and `submitted_by` never changes;
   - program files can only be added, changed or deleted with the author's own
     `<login>--` prefix;
   - a whole cell can only be deleted by its submitter, and only when it has no programs
     by others.
7. At most 10 pull requests by the same author in 24 hours.

Files that main changed after a pull request was made cannot be changed by that pull
request; update your fork and submit again.

## Development

The tools use the Python standard library only.

```sh
python3 -m unittest discover -s tools/tests -v
python3 tools/build_index.py --repo .
python3 tools/validate.py --repo . --base <sha of main> --head <sha of the pull request> --author <login>
```

`validate.py` reads the pull request only as git objects; the workflow never checks out or
runs anything from a pull request. Exit codes: 0 accepted, 1 rejected (`REJECTED:` lines),
2 changes outside `cells/` (`SKIP:` line), 3 error.

## License

The data (`cells/` and `index.json`) is released under
[CC0 1.0](LICENSE): no rights reserved. By submitting you confirm that the photos are your
own and that you release them and your programs under CC0.

The tools in `tools/` and the workflow are under the [MIT License](LICENSE-CODE).
