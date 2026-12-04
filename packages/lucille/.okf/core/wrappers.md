---
type: concept
title: lucille.core.wrappers
description: Site wrapper programs declared in lucille.toml ([wrappers.NAME], wraps = "dli"): a CALL to one is read like the DL/I interface it wraps
tags: [core, config, toml, wrappers, ims, dli]
timestamp: 2026-12-03
---
# lucille.core.wrappers

Many shops never `CALL 'CBLTDLI'`: application code calls a home-grown front
end and only that program makes the DL/I call. The caller's source then names
no IBM interface, so no segment is seen. A `[wrappers.NAME]` table of
`lucille.toml` (or `[tool.lucille.wrappers.NAME]`) declares such a program;
`NAME` is the program the code CALLs, compared in upper case.

```toml
[wrappers.DBIO]
wraps = "dli"            # CBLTDLI's order: function, PCB, I/O area, SSAs

[wrappers.DBACCESS]
wraps = "dli"
function_arg = 2         # 1 is the first CALL argument
pcb_arg = 1
ssa_arg = 4              # the first SSA; every later argument is one too,
                         # except those another *_arg key names

[wrappers.GETCUST]
wraps = "dli"
function = "GU"          # fixed values: the wrapper always makes this call
segments = ["CUSTOMER"]
```

- `load_wrappers(start_dir=None)` reads the nearest config
  (`lucille.core.config.load_config`) and returns `{PROGRAM: Wrapper}`; empty
  with no config or no table. `wrappers_from(project_file)` does the same for
  a config already read.
- `Wrapper` (frozen, picklable: the scan hands it to its worker processes):
  `program`, `wraps`, `function_arg`, `pcb_arg`, `io_area_arg`, `ssa_arg`
  (1-based positions, `None` when not read), `function`, `segments`,
  `system_type` (`IMS`).
- **Defaults.** With `wraps` alone the positions are 1, 2, 3, 4. As soon as
  one `*_arg`, `function` or `segments` key is given, only the stated ones
  are read (a wrapper with a fixed function has no function argument to
  guess).
- **Errors** are `ConfigError` naming the file and `[wrappers.NAME]`: a
  missing or unknown `wraps` (`KINDS` is `("dli",)`), an unknown key, a
  position that is not an integer of 1 or more, two of `function_arg` /
  `pcb_arg` / `io_area_arg` / `ssa_arg` naming one argument, `function` with
  `function_arg`, `segments` with `ssa_arg`, a segment name over 8
  characters, a name that is no program name, one program in two cases.

Who reads it: `lucille.cobol`'s `IMSSegmentAnalyzer(wrappers)` (the calls),
`lucille.scan` (`runner._load_wrappers`; the rows) and `lu cobol analyze
ims-dli`. Only DL/I is wrapped today; a new kind adds a value to `KINDS` and
`SYSTEM_TYPES` and a reader beside the interface it stands for.

Tests: `tests/core/test_wrappers.py`, `tests/scan/test_scan_wrappers.py`.
