# Simple STEP

Export KiCad board as a STEP optimized to be loadable by CAD software like Fusion (simplified STEP + PNGs).

A regular STEP export models every pad, track, silkscreen stroke and soldermask opening as real geometry. On a dense board that can be tens of megabytes of tiny faces that make CAD software crawl, even though an enclosure only needs the board's shape, its holes and the parts on it. This plugin exports just that, and puts the artwork back as pictures you can lay on the model.

Part of [KiCad Simple Tools](../README.md), see there for requirements and installation.

## What it does

The plugin adds a **Simple STEP export** button to the PCB editor's toolbar. Clicking it saves the board and writes three files next to the `.kicad_pcb`. They're named after the board, and each run overwrites them:

| File                        | Contents                                                                                                                                  |
| --------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------- |
| `<board>-simple.step`       | The board body and component 3D models, without copper, silkscreen or soldermask geometry. Its origin is the centre of the board outline. |
| `<board>-simple-top.png`    | The top side, as seen from above.                                                                                                         |
| `<board>-simple-bottom.png` | The bottom side, as seen from below, so it's mirrored compared to KiCad's view.                                                           |

The pictures show copper, soldermask, pad finish and silkscreen in the colours set in the board's stackup, at 40 px/mm (about 1000 dpi). A custom colour's opacity is kept too: with a transparent soldermask (for example `#00000000`), the bare board and the copper under the mask show through. Each one covers exactly the board outline's bounding box. The area outside the outline, cutouts and pad holes are transparent.

To use them, put each picture on its face of the board, centred on the STEP's origin and scaled to the board's width and height. When the export finishes, the plugin shows the board's size.

### Several boards in one file

A `.kicad_pcb` can hold several separate boards, each with its own closed outline on Edge.Cuts, for example a main board and a front panel board drawn next to each other. The plugin then writes the three files for each board, numbered from the top of the sheet down, and left to right within a row:

| File                          | Contents                                                   |
| ----------------------------- | ---------------------------------------------------------- |
| `<board>-simple-1.step`       | The first board and its parts, centred on its own outline. |
| `<board>-simple-1-top.png`    | Its top side.                                              |
| `<board>-simple-1-bottom.png` | Its bottom side.                                           |
| `<board>-simple-2.step` …     | The same for the second board, and so on.                  |

A file with a single board keeps the names without a number. Each STEP holds only its board's outline and the footprints placed on it; each picture covers only its board's outline.

## Usage

Open a board in the PCB editor and click **Simple STEP export**. A small window shows which step is running: an export takes a few seconds to half a minute, depending on how many 3D models the board has. When it's done, a message lists the files it wrote, or explains what went wrong.

The board is saved before exporting, because the export works from the file on disk. That way the files always match what's on screen.

Dependencies installed into the plugin's environment on first use: [kicad-python](https://pypi.org/project/kicad-python/) and [Pillow](https://pypi.org/project/pillow/).

## How it works

Everything is produced with `kicad-cli` from the saved board:

- **STEP:** `kicad-cli pcb export step`, without copper, silkscreen or soldermask, and with the origin moved to the centre of the board outline.
- **Board shape:** a board-only STL export, read for the exact outline, cutouts and pad holes, from the same body the STEP has.
- **Artwork:** a black-and-white SVG of each copper, soldermask and silkscreen layer. The plugin rasterises these itself, cropped to the outline, and colours them from the stackup. (KiCad 10's PDF plots place thick text slightly wrong, so they aren't used.)
- **Several boards:** each connected piece of the board-only STL is a board. Each footprint goes to the board under it (or the nearest one), and each board is exported from a temporary copy of the file that keeps only its own outline and footprints.

## Files

```
plugins/
  plugin.json       KiCad API plugin description: the toolbar action and its icons
  simple_step.py    the toolbar action: talks to KiCad and shows the result
  exporter.py       the export itself: needs only kicad-cli and Pillow
  svgraster.py      draws KiCad's layer SVGs into the pictures
  requirements.txt  installed by KiCad into the plugin's environment
metadata.json       Plugin and Content Manager package description
resources/icon.png  package icon
```

It also uses `boards.py` and `ui.py` from [`common/`](../common/), which the build copies into the package.

To try the export without KiCad running, with Pillow installed:

```bash
python simple-step/plugins/exporter.py path/to/board.kicad_pcb [path/to/kicad-cli]
```
