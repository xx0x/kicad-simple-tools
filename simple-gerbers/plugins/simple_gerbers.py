"""Toolbar action: save the open board, write its fabrication files with gerbers.py into
simple-gerbers/ next to the board file, and say how it went.

The board is saved first because the export works from the file on disk, through kicad-cli, and
should match what is on screen. A small window (ui.py, shared with the other Simple tools) shows
which step is running and is replaced by the result at the end.
"""

import os
import sys
import traceback

from kipy import KiCad

import gerbers  # also makes common/ importable in a working copy
from ui import Ui, board_path

TITLE = "Simple Gerbers export"


def run_export(ui):
    """Save and export the open board. Returns (message, is_error)."""
    try:
        kicad = KiCad()
        board = kicad.get_board()
        path = board_path(board)
        ui.say("Saving " + os.path.basename(path) + "...")
        board.save()
        results = gerbers.export(path, kicad.get_kicad_binary_path("kicad-cli"),
                                 say=ui.say, tick=ui.tick, plan=ui.plan)
    except gerbers.ExportError as error:
        return "Export failed:\n\n" + str(error), True
    except Exception:
        return "Export failed:\n\n" + traceback.format_exc(), True
    return result_message(results), False


def result_message(results):
    """What was written, per board."""
    folder = os.path.dirname(results[0][0]["gerber"])
    lines = []
    for n, (outputs, size, bom, cpl) in enumerate(results):
        if len(results) > 1:
            lines.append("Board {}: {:g} x {:g} mm".format(n + 1, round(size[0], 3),
                                                          round(size[1], 3)))
        lines += [os.path.basename(p) for p in outputs.values()]
        lines.append("BOM {} lines, CPL {} parts".format(bom, cpl))
        lines.append("")
    count = "" if len(results) == 1 else "The file holds {} boards.\n\n".format(len(results))
    return "Export OK, these files were created in\n{}:\n\n{}{}".format(
        folder, count, "\n".join(lines).rstrip())


def main():
    # Saving, then the steps gerbers.export() announces: two for a single board, until it
    # reports more through plan().
    ui = Ui(TITLE, 3)
    message, error = run_export(ui)
    ui.finish(message, error)
    return 1 if error else 0


if __name__ == "__main__":
    sys.exit(main())
