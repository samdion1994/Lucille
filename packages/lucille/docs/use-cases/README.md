# Use cases

[All commands](../README.md)

Each page is one question, the command that answers it, and the output of a real run on [AWS CardDemo](https://github.com/aws-samples/aws-mainframe-modernization-carddemo) (31 programs, 38 jobs) unless the page says otherwise, shortened where you see `...`. Some you type yourself; some you ask your AI agent, and Lucille answers for it.

| Use case | You get |
| --- | --- |
| [If I change a shared routine, what do I impact?](shared-routine.md) | Who calls a routine, through copybooks too: the programs and call sites to retest |
| [What does this job touch?](job-reach.md) | The programs a job runs and calls, the copybooks, and every dataset read or written |
| [Nobody remembers how this app works](documentation.md) | A page per program and job with diagrams, and a map of the checkout to click through |
| [What actually runs when the whole batch runs?](whole-app-run.md) | Every job run off the mainframe, with the path each program took and the lines that ran |
| [Can you generate some data so I can test this app on the mainframe?](test-data.md) | A file per input dataset, ready to upload: EBCDIC, keys in order, and fields that match across files |
| [How big and risky is this program?](metrics.md) | Size, complexity, dead code, what a change reaches, tests and a risk score, in a few lines |
| [Is this code still used?](unused-code.md) | The copybooks nothing copies and the programs nothing calls or runs, with what could not be checked |
| [Can I test this without a mainframe?](unit-test.md) | A unit test with calls, files and SQL replaced by test data, run under GnuCOBOL |
| [My AI agent keeps guessing](agent-setup.md) | One command, and the agent runs Lucille for the facts instead of reading code by eye |
| [What breaks if I widen this field?](widen-field.md) | Before any edit: programs to change and recompile, records and files that change size, jobs to rerun |
| [Who writes and reads this dataset?](dataset-users.md) | Every job step and program that writes or reads a dataset, split into jobs that change it and jobs that only read it |
| [If this input value changes, which outputs change?](value-reach.md) | A value followed through every job that reads the dataset, with the line of each step |
| [Which paragraphs can never run?](dead-paragraphs.md) | The paragraphs nothing reaches in a program |
| [Where does each field sit in the record?](record-offsets.md) | The byte offset and length of every field |
| [Did the agent's edit break something?](edit-check.md) | After each agent edit: every reference it broke, here and in the programs that reach it |
| [Which programs are low-hanging fruit to migrate first?](migration-candidates.md) | Programs ranked by risk, blast radius, and mocks needed—so you migrate isolated leaves first and retire dead code |
