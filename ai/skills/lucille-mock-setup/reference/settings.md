# Every setting the setup may write

Three places, in the order to prefer them. Precedence everywhere: an
explicit CLI flag (or a VS Code setting the extension turns into one) beats
the config file, which beats the built-in default.

## 1. `lucille.toml` at the repository root

One file for every lucille command, in TOML. Found by walking up from the
current folder (from the `.cut` file's folder when the extension runs the
CLI); the nearest `lucille.toml` wins, or a `pyproject.toml` with a
`[tool.lucille]` table (then every table below is spelled
`[tool.lucille.cobol.project]`, `[tool.lucille.mock]`, ...). Paths resolve
against the file's own folder; `~`, `$VAR` and `${VAR}` are expanded.
Unknown keys are an **error**, not ignored. Full schema:
`design/cobol/project-config.md` in the lucille repository.

The old `cobol.yml`, `mockymock.toml` and `[tool.mockymock]` are no longer
read; `lu config migrate` moves them into `lucille.toml`.

### `[cobol]` `version`

`1`. Any other value is refused.

### `[cobol.project]` (shared with lu cobol and the COBOL Analyzer extension)

lu mock reads two of these keys; the others are lu cobol's and are
safe to keep.

| Key | Shape | lu mock uses it for |
|---|---|---|
| `copybook_path` | list of folders (or one string) | Where `COPY` and `EXEC SQL INCLUDE` members are searched, in order. Fills `--copybook-path`. |
| `seed` | integer | Seed for generated test data, so `generate`/`fixtures` give the same values on every machine. Fills `--seed`. |

lu cobol-only keys you may meet: `callee_path`, `proc_path`,
`source_format` (`auto`/`fixed`/`free`), `debug_lines`, `dialect`,
`error_recovery`, `extensions`, `define`, `abend_programs`. The tables `[cobol.data]`,
`[cobol.lint]`, `[cobol.limits]`, `[cobol.analyzer]` and `[jcl.lint]`
belong to the other commands; leave them alone.

### `[mock]` (this CLI's own; overrides `[cobol.project]`)

| Key | Shape | Default | Meaning |
|---|---|---|---|
| `test_root` | folder | `tests` under the project root | Where new suites go and where `lu mock run`/`lint` with no arguments look for `.cut` files. New suites mirror the program's folder under the source root. |
| `source_root` | folder | `src` if it exists, else the project root | Where the programs live, for that mirroring. |
| `ai_mode` | `hands-on` \| `guided` \| `hands-off` | `guided` | How often an AI assistant checks in while building a suite (`lu mock skills mode`). |
| `copybook_path` | list of folders | from `[cobol.project]` | The same as `[cobol.project]`'s, for lu mock only. Prefer `[cobol.project]`, which every command reads. |
| `seed` | integer | from `[cobol.project]` | The same as `[cobol.project]`'s, for lu mock only. |
| `copybook_aliases` | table `MEMBER = "file"` (`[mock.copybook_aliases]`) | none | A member whose file name the search can never match (`GTTLBI0A = "export/m0042.txt"`). The file must exist; relative to the config file. |
| `copybook_extensions` | list of extensions | `.cpy .cbl .cob .copy .cblcpy .dcl .dclgen .inc .txt` and none | Which differently named files in a copybook folder are matched to a member automatically, in any case (`gttlbi0a.copy` -> `GTTLBI0A`). `[]` turns the automatic matching off. |
| `ims_call_names` | list of program names | none | Your site's own wrappers around the IMS DL/I call interface (`["CBLTWRAP1", "CBLTWRAP2"]`), called like `CBLTDLI` (`USING function PCB ...`). `generate` then answers them as DL/I calls: a blank PCB status on success, and `QC`/`GE`/`GB` where a loop waits for the end of the messages or segments. CBLTDLI and CEETDLI are always known. |
| `dialect` | table (`[mock.dialect]`) | none | Shop compiler parity options (`trunc = "STD" \| "OPT" \| "BIN"`, `collating = "EBCDIC" \| "ASCII"`, `signs = "mainframe" \| "native"`, `codepage = "cp037"`, `arith = "COMPAT" \| "EXTEND"`). Maps to GnuCOBOL compile flags and clears neutralized `dialect_risk` entries. |
| `profiles` | table (`[mock.profiles.<name>]`) | none | Named reusable mock sets opted into explicitly by suites via `USE PROFILE "<name>"` (each table supplies `mocks = [...]` and/or `cut = "path.cut"`, plus optional `description`). |

Not configurable, on purpose: `--timeout`, and every per-run choice
(`--case`, `--tag`, report paths).

Without any copybook setting, lu mock still looks in folders named
`copybooks`, `copybook`, `copylib`, `copy`, `cpy`, `dclgen` or `include`
under the program's folder and beside it. A repository laid out that way
needs no `copybook_path` for lu mock, but the other commands do not have
that default, so writing it down in `lucille.toml` is still worth it.

```toml
[cobol]
version = 1

[cobol.project]
copybook_path = ["copylib"]

[mock]
test_root = "tests"
ai_mode = "guided"
```

## 2. `.vscode/settings.json` (the lu mock VS Code extension)

Extension id `lanparty.mockymock-vscode`. All defaults work; write only
what the developer chose.

| Setting | Type | Default | Meaning |
|---|---|---|---|
| `mockymock.copybookPaths` | array of folders | unset | Copybook folders for this editor. **Replaces** the config file's `copybook_path` (it is passed as `--copybook-path`). `~`, `${userHome}`, `${workspaceFolder}`, `${workspaceFolder:name}` expanded; relative to the workspace folder. `[]` turns off everything the extension adds (see below). |
| `mockymock.toolchain` | `auto` \| `bundled` \| `docker` | `auto` | Where tests compile and run. `auto`: the GnuCOBOL bundled with the extension when there is one for the platform (Linux, Windows), otherwise Docker. `bundled`: always the bundled one (Docker on a platform without it). `docker`: always the locked-down container. |
| `mockymock.lintOnSave` | boolean | `true` | Lint `.cut` files on open and save. Offline, no Docker. |
| `mockymock.newTestSuite.casePerParagraph` | boolean | `false` | **New Test Suite** writes one case per paragraph that touches a boundary instead of one per scenario through the entry point. |
| `mockymock.maxParallelRuns` | number | `1` | `.cut` files run at once. Window-scoped (user settings, not per folder). |
| `mockymock.executablePath` | string | `""` | A `lu mock` CLI to use instead of the bundled one. Leave empty unless the developer already uses another build (e.g. `.venv/bin/mockymock`). |

### How the copybook lists combine

The extension finds copybook folders in up to four places and passes them
to the CLI like this:

1. `mockymock.copybookPaths`, when set, goes on `--copybook-path` and
   **replaces** the config file's list.
2. When it is unset, `cobolAnalyzer.copybookPaths` (the COBOL Analyzer
   extension's setting) and the `local` library locations of a
   `zapp.yml`/`zapp.yaml` at the workspace root go on
   `--extra-copybook-path`, which **adds** them after the config file's
   list.
3. `"mockymock.copybookPaths": []` passes nothing from the extension:
   only the config file decides.

So the clean setup is `lucille.toml` alone. If the repository keeps a
`zapp.yml` (IBM Z Open Editor), its locations are added on top
automatically; there is no need to repeat them anywhere.

## 3. Environment variables (terminal and CI)

The extension sets these itself for the CLI it spawns. Outside VS Code they
are the developer's choice; tell them, do not set them.

| Variable | Meaning |
|---|---|
| `LUCILLE_MOCK_TOOLCHAIN` | `auto` (default: native when a GnuCOBOL is found or a pinned tree can be downloaded with a C compiler on PATH for non-Windows trees, else Docker when a `docker` program is on PATH, else native, whose error says how to set up GnuCOBOL) \| `native` \| `docker`. `native` compiles with GnuCOBOL on this machine; `docker` in the hardened `lucille-cobc` container. |
| `LUCILLE_MOCK_GNUCOBOL_HOME` | A GnuCOBOL tree (`bin/`, `lib/`, `include/`, `share/gnucobol/{config,copy}`), e.g. the extension's own `<extension dir>/gnucobol`. Unset: a GnuCOBOL 3.2+ `cobc` on PATH, else the Windows All-in-One installer's folder, else the pinned 3.2 tree downloaded by `lu mock setup`. |
| `LUCILLE_MOCK_GCOV` | The `gcov` to use for coverage with the native toolchain, when the one on PATH does not match the compiler. |
| `LUCILLE_MOCK_CURRENT_DATE` | The clock test programs see (`FUNCTION CURRENT-DATE`, `ACCEPT ... FROM DATE/TIME`). Fixed at `2026/01/15 10:30:00.00` by default so recorded expectations stay stable; `real` uses the wall clock. |
| `LUCILLE_MOCK_AFFECTED_HOOK` | `off` stops the cobol-testing plugin's post-edit hook (`lu mock affected --hook`, which runs the suites an edit can break). |
| `LUCILLE_MOCK_APP_DIFF_HOOK` | `off` stops the cobol-testing plugin's prompt hook (`lu mock app diff --hook`, which runs the batch module at HEAD and with an uncommitted change when a prompt asks about datasets). |
| `LUCILLE_MOCK_BINARY_CACHE_DIR` | Override directory for the content-addressed compiled GnuCOBOL binary cache (`<state>/cache/binaries` by default). |
| `LUCILLE_MOCK_NO_CACHE` | Set to `1` / `true` to bypass the compiled-binary cache and invoke `cobc` fresh on every run. |
| `LUCILLE_MOCK_SHOW_PII` | Set to `1` to print the expected and actual values of fields named as personal data (`CUST-SSN`, `EMAIL-ADDR`) in field-level record differences. Unset, such a field is named and said to differ, without its values. |

## Not part of an editor setup: the LegacyLens runner

`lu mock runner` claims test jobs from a LegacyLens backend. It takes
flags, not config: `--url` (default `$LEGACYLENS_URL`), `--token-env`
(the variable holding the runner token, default `RUNNER_TOKEN`), `--name`,
`--work-dir`, `--poll-interval`, `--suite-timeout`, `--log-file`. Set it up
only when asked, and never write the token to a file in the repository.
