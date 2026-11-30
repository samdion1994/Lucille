"""``lu testdata``: input files for a checkout's batch programs, ready to
upload to z/OS.

:mod:`.plan` reads the scan database for what to generate (the datasets
COBOL programs read, the record each is read into, its key, the job that
loads it, and which fields of one file are used as the key of another);
:mod:`.build` generates the records and makes those fields agree;
:mod:`.cli` is the command.
"""
