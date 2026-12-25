# Scan-speed corpus

`generate.py` deterministically adds members to the shared `examples/`
application, preserving the original 240-job fixture. The generator is safe to
rerun and writes only its namespaced members.

The completed application targets 1,200 JCL jobs, 800 JCL PROCs, 50 HLASM
members, 240 combined BMS/MFS definitions, 16 REXX execs, 2,300 COBOL
copybooks, and 1,000 COBOL programs. Each generated COBOL program COPYs five
or six distinct generated copybooks; all 2,180 generated copybooks are used.
Generated jobs reference the generated programs and PROCs.

From the repository root, regenerate with:

```sh
uv run python packages/lucille/examples/scan-speed/generate.py
```

From this directory, scan the whole application with `lu scan ..` or scan the
repo's `examples/` folder with `lu scan packages/lucille/examples`.