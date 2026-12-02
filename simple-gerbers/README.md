# Simple Gerbers

Gerbers, drill files, BOM and CPL for a fab, in the same format as the [JLCPCB plugin](https://github.com/Bouni/kicad-jlcpcb-tools) makes them, with one set per board when a `.kicad_pcb` holds several boards.

Part of [KiCad Simple Tools](../README.md), see there for requirements and installation.

## What it does

The plugin adds a **Simple Gerbers export** button to the PCB editor's toolbar. Clicking it saves the board and writes three files into a `simple-gerbers/` folder next to the `.kicad_pcb`. They're named after the board, and each run overwrites them:

| File                       | Contents                                                                                                                                                                                       |
| -------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GERBER-<board>.zip`       | Gerbers and Excellon drill files (plated and non-plated, with PDF drill maps), with the JLCPCB plugin's settings, layers and file names (`<board>-CuTop.gbr`, `<board>-MaskTop.gbr`, …, `<board>-PTH.drl`). |
| `BOM-<board>.csv`          | `Comment, Designator, Footprint, Quantity`: the plugin's BOM without the LCSC column. Parts are grouped by value and footprint.                                                                 |
| `CPL-<board>.csv`          | `Designator, Val, Package, Mid X, Mid Y, Rotation, Layer`: the plugin's placement file.                                                                                                        |

Layers written: copper (inner layers as `CuIn1`, `CuIn2`, …), silkscreen, soldermask, paste and the outline, plus any user layer whose name contains `JLC_` (for example a stiffener drawing), just like the plugin.

Do-not-populate parts are left out of both CSVs; parts marked "exclude from BOM" or "exclude from position files" are left out of that one. CPL positions are the centre of each footprint's pads, relative to the drill/place file origin, with Y pointing up. Rotations are KiCad's, without the per-part rotation corrections the JLCPCB plugin can apply, so check the placement preview when ordering assembly.

### Several boards in one file

A `.kicad_pcb` can hold several separate boards, each with its own closed outline on Edge.Cuts, for example a main board and a front panel board drawn next to each other. A fab would make that as one board. This plugin writes the three files for each board instead, numbered from the top of the sheet down, and left to right within a row (the same numbering as Simple STEP):

```
simple-gerbers/
  GERBER-<board>-1.zip   BOM-<board>-1.csv   CPL-<board>-1.csv
  GERBER-<board>-2.zip   BOM-<board>-2.csv   CPL-<board>-2.csv
  …
```

A file with a single board gets the names without a number.

Each board gets its own outline and what lies on it: footprints, tracks, vias, graphics, text and zones. A filled shape or zone that reaches over several boards (a soldermask opening drawn over two of them, say) goes into each of them, and zones are refilled within each board's outline, so a fill never reaches into a neighbour.

## Usage

Open a board in the PCB editor and click **Simple Gerbers export**. A small window shows which step is running; an export takes a few seconds per board. When it's done, a message lists the files it wrote, or explains what went wrong.

The board is saved before exporting, because the export works from the file on disk. The board itself isn't changed: everything is done on temporary copies.

Dependencies installed into the plugin's environment on first use: [kicad-python](https://pypi.org/project/kicad-python/) only.

## Differences from the JLCPCB plugin

Apart from the board splitting and the missing LCSC column, the files are meant to be identical. They were compared with the plugin's output (kicad-jlcpcb-tools 2026.04.03) on boards with 2 and 4 layers, many zones, JLC_ user layers, and several boards in one file: drill files, BOM, CPL and every gerber match, with two exceptions, both deliberate:

- **Silkscreen on boards without soldermask.** Both subtract the soldermask openings from the silkscreen, so no silkscreen lands on pads. But KiCad subtracts *every* opening, also a board-sized shape drawn on the mask layers to leave a board without soldermask, which wipes out all of its silkscreen, while a fab prints silkscreen on bare board just fine. This plugin plots the silkscreen without the board-level shapes and zones on the mask layers: it's still cut back around pads, but not across the whole board.
- **Soldermask openings of non-plated holes on the top.** In KiCad 10 the JLCPCB plugin leaves the top mask openings of NPTH pads out of `MaskTop` (it compares layer numbers that changed in KiCad 10). This plugin uses KiCad's own export, which has them on both sides.

## How it works

Everything is produced with `kicad-cli` from copies of the saved board, with no pcbnew Python bindings:

- **Boards:** a board-only STL export; each connected piece of its top face is a board.
- **Splitting:** the `.kicad_pcb` is split at the text level. Each item is assigned to the board it lies on, and each board's copy keeps only its items.
- **Gerbers and drill:** `kicad-cli pcb export gerbers` and `pcb export drill` with the JLCPCB plugin's settings, then renamed to its file names and zipped.
- **BOM and CPL:** read from the board copy's footprints.

## Files

```
plugins/
  plugin.json         KiCad API plugin description: the toolbar action and its icons
  simple_gerbers.py   the toolbar action: talks to KiCad and shows the result
  gerbers.py          the export itself: needs only kicad-cli
  requirements.txt    installed by KiCad into the plugin's environment
metadata.json         Plugin and Content Manager package description
resources/icon.png    package icon
```

It also uses `boards.py` and `ui.py` from [`common/`](../common/), which the build copies into the package.

To try the export without KiCad running:

```bash
python3 simple-gerbers/plugins/gerbers.py path/to/board.kicad_pcb [path/to/kicad-cli]
```
