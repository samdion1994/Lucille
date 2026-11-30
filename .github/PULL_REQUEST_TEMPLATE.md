## Summary

<!-- Briefly explain what this PR changes and why. -->

## Related issue

<!-- Closes #... (if applicable) -->

## Checklist

- [ ] Commit / PR title follows [Conventional Commits](https://www.conventionalcommits.org/)
- [ ] `ruff check .` and `ruff format --check .` pass in `packages/lucille/`
- [ ] Ratchets pass (`mypy_ratchet.py`, `complexity_ratchet.py`, `silent_except_ratchet.py`)
- [ ] `lint-imports --no-cache` and `python tools/okf_check.py` pass
- [ ] Relevant `.okf/` pages updated if covered source files changed
- [ ] Tests added/updated and passing (`pytest`)
