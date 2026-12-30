# Changelog

## 0.3.3 - 2026-12-30

* A global label named like a power symbol (`GND`, `+3V3`) becomes a power port. Before, it became a port, which Altium
  never joins with a power port: one KiCad net was two Altium nets of the same name, and *Update PCB* took the net off
  pads.
* New check: a KiCad net that Altium compiles into several nets of the same name is reported as an error.
* Library footprints are centred on the library origin. Before, they lay 50000 mil away from it, so a part placed or
  updated from the generated PcbLib had its pads far away from the part. The board itself was not affected.
  Libraries of earlier conversions have this error.
* Reference and value texts that KiCad stores at 180 or 270 degrees are justified to the correct side.
* *Update PCB* keeps net classes and differential pairs that exist only on the board, and the nets of single pins.
  A class removed from the design on purpose has to be deleted on the board by hand.

## 0.3.2 - 2026-12-29

* Custom-shape pads of bottom-side parts: their copper is no longer mirrored to the wrong side of the pad. Chamfered
  and trapezoid pads of bottom-side parts are corrected the same way.
* Drawings on Mechanical 17 and above stay on their own layer; before, all of them were merged on Mechanical 16.
* New check after the conversion: the copper of custom, chamfered and trapezoid pads and every drawing, with its
  layer, are read back from the saved PcbDoc and compared with KiCad. Misplaced copper is reported as an error.
* Short circuits reported by Altium's DRC are errors, except the overlap of a part's own net-less copper with its own
  pads, which the KiCad footprint has too and which is listed as a warning.
* Point anchors of custom pads are no longer counted as missing pads.
* Wizard, result page: new tile *Shapes in place*; the numbers of all tiles fit when there are more than five.

## 0.3.1 - 2026-11-23

* Schematic symbols are built as one piece: a click on a line, arc or pin of a part selects the whole part, with
  its selection box around the symbol, as for parts placed from an Altium library. Before, single lines could
  be dragged out of a part. Applies to the placed parts and to the generated schematic library.

## 0.3.0 - 2026-11-23

* Built-in manufacturing-output templates: an Output Job with ten containers and a seven-sheet Draftsman
  fabrication drawing, so manufacturing outputs work without a template of your own. Made on a synthetic test
  board (`devtools/template_board.py`, `devtools/make_builtin_templates.py`); they hold no product data.
* Template choice: your own templates stay the default when Convi finds them; wizard *Template* list (yours,
  built-in, other folder) and `--output-template auto|builtin|DIR`.
* README: wizard screenshots and the built-in Draftsman drawing.

## 0.2.0 - 2026-11-23

* Manufacturing outputs (optional): your own Altium Output Job and Draftsman template are retargeted to the
  converted board (paths, DNP variant, mechanical layers by purpose, inner copper layers, drill pairs, one
  Draftsman view per copper layer, views scaled to their frames) and run after the conversion. Wizard step
  *Options & outputs*, command line `--outputs [all|NAME,NAME]` and `--list-outputs`.
* New wizard: five steps (project, check, options and outputs, convert, result) with the workspace project list,
  live stages and log, and the verification results in numbers. The previous Tk wizard stays as a fallback
  (`CONVI_GUI=classic`).
* Part values are no longer shown on the board (they stay in the BOM and the component parameters).
* Board-only footprints that share a reference (e.g. logos `G***`) get unique designators.
* `convi_report.json` records the KiCad source folder.
* New dependencies: `lz4`, `customtkinter` (run `install.bat` again after updating).
* `Convi.bat` keeps the window open when Convi stops with an error.

## 0.1.0 (R1) - 2026-11-20

First public release.

* Complete KiCad 10 project conversion (also reads KiCad 6 to 9 and 10.99 files) into a native Altium Designer
  project: PrjPcb, SchDoc per sheet instance, SchLib, PcbDoc, PcbLib with embedded STEP bodies.
* Built-in verification in Altium: pin-by-pin connectivity, ECO preview, PcbDoc read-back, DRC with every
  remaining violation classified, BOM comparison.
* Rules from net classes, project settings and `.kicad_dru` custom rules; KiCad severities and DRC exclusions.
* Copper pours in KiCad priority order with neck-width refinement against KiCad's fill.
* Hierarchical schematics with ports, power ports, signal harnesses for group buses, repeated sheets,
  optional customer sheet templates.
* Wizard (`Convi.bat`) and command line (`convi inspect`, `convi convert`).
