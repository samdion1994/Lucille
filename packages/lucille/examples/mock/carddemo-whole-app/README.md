# carddemo-whole-app: run a whole application and record what executed

Runs the daily batch cycle of [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo)
with `lu mock app run --trace` (20 jobs, 67 steps, 4 COBOL programs traced)
and writes the execution path to read (`out/trace/path.md`) and each program's
source with the lines that ran marked (`out/trace/index.html`). CardDemo is not in this repository; clone it first.

```bash
git clone https://github.com/aws-samples/aws-mainframe-modernization-carddemo
./run.sh aws-mainframe-modernization-carddemo out
```

Needs `lu` and GnuCOBOL 3.2 or later (`lu mock setup --check`). About 20 seconds.

`run.sh` is the whole thing: three `lu` commands. The run reads CardDemo's own
EBCDIC sample files (`app init --data`, `--signs mainframe`); no data is converted by hand.

What each step does, its output, and what is still done by hand:
[docs/mock/whole-app.md](../../../docs/mock/whole-app.md).
