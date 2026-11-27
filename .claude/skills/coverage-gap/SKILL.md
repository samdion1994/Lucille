---
name: coverage-gap
description: Find lucille.jcl modules with lowest test coverage and suggest which tests to add
disable-model-invocation: true
---

Run the following command and report the results:

```bash
cd packages/lucille
pytest -n auto -q 2>/dev/null; python -m coverage report --sort=cover --include='src/lucille/jcl/*'
python tools/coverage_floors.py
```

Then:
1. List the modules below 95% coverage, sorted from lowest to highest.
2. For each under-covered module, name the corresponding test file in `tests/jcl/unit/` and suggest 2-3 specific scenarios that are likely missing (based on the module's purpose from `src/lucille/jcl/CLAUDE.md`).
3. Remind the user they can run `/gen-test src/lucille/jcl/<module>.py` to generate tests for any of these modules.
