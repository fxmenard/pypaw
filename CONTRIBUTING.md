# Contributing to pypaw

Thanks for helping! pypaw follows the spirit of [TM1py](https://github.com/cubewise-code/tm1py):
one service class per kind of PAW object, thin objects over the JSON PAW returns, and
no hidden magic.

## Set up

```bash
python -m venv .venv
.venv\Scripts\activate          # Windows  (source .venv/bin/activate elsewhere)
pip install -e ".[dev,tm1py]"
pytest
ruff check src tests && ruff format src tests
```

## Guidelines

- Every new endpoint gets a method on the matching service and an offline test with `responses`.
- Note the PAW release that introduced the endpoint in the docstring (e.g. *PAW 2.1.25 / 3.1.12*).
- If you validated an endpoint against a live PAW, say which version in the pull request.
- Never commit credentials, tenant ids or token caches.

## How changes land

`main` is protected: every change arrives through a pull request, passes CI and is
reviewed and merged by the maintainer. Open an issue first for anything larger than a
fix, so we can agree on the approach before you write code.

## Releasing (maintainer)

1. Set the version in `src/pypaw/_version.py` (e.g. `0.1.0`) and move the
   `[Unreleased]` entries of `CHANGELOG.md` under that version with today's date.
2. Commit, then tag and push: `git tag v0.1.0 && git push origin main v0.1.0`.
3. The Release workflow tests, builds and waits for approval in the `pypi`
   environment, then publishes to PyPI with Trusted Publishing (no token).
4. Set the version to the next `.dev0` (e.g. `0.2.0.dev0`).
