"""Toolbar action: save the open board, export it with exporter.py next to the board file, and say
how it went.

The board is saved first because the export works from the file on disk, through kicad-cli, and
should match what is on screen. A small window (ui.py, shared with the other Simple tools) shows
which step is running - the export takes a while, and a button that seems to do nothing gets
clicked again - and is replaced by the result at the end.
"""

import os
import sys
import traceback

from kipy import KiCad

import exporter  # also makes common/ importable in a working copy
from ui import Ui, board_path

TITLE = "Simple STEP export"


def run_export(ui):
    """Save and export the open board. Returns (message, is_error)."""
    try:
        kicad = KiCad()
        board = kicad.get_board()
        path = board_path(board)
        ui.say("Saving " + os.path.basename(path) + "...")
        board.save()
        results = exporter.export(path, kicad.get_kicad_binary_path("kicad-cli"),
                                  say=ui.say, tick=ui.tick, plan=ui.plan)
    except exporter.ExportError as error:
        return "Export failed:\n\n" + str(error), True
    except Exception:
        return "Export failed:\n\n" + traceback.format_exc(), True
    return result_message(os.path.dirname(path), results), False


def result_message(folder, results):
    """What was written, and the size each board's pictures cover."""
    names = "\n".join(os.path.basename(p) for outputs, _ in results for p in outputs.values())
    if len(results) == 1:
        sizes = "The pictures cover the board outline exactly: {:g} x {:g} mm.".format(
            *results[0][1])
    else:
        boards = "\n".join("Board {}: {:g} x {:g} mm".format(n + 1, *size)
                           for n, (_, size) in enumerate(results))
        sizes = ("The file holds {} boards. Each board's pictures cover its outline exactly:\n"
                 "{}".format(len(results), boards))
    return "Export OK, these files were created in\n{}:\n\n{}\n\n{}".format(folder, names, sizes)


def main():
    # Saving, then the steps exporter.export() announces: three for a single board, until it
    # reports more through plan().
    ui = Ui(TITLE, 4)
    message, error = run_export(ui)
    ui.finish(message, error)
    return 1 if error else 0


if __name__ == "__main__":
    sys.exit(main())
