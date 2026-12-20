# Tests

The test suite runs offline: every PAW answer is mocked with
[`responses`](https://github.com/getsentry/responses) or a small in-memory fake, so it
needs no environment variable, no network and no PAW.

```bash
pip install -e ".[dev]"      # add ,tm1py to also run the TM1py bridge test
python -m pytest -q
ruff check .
```

The scripts that talk to a real PAW are in `examples/`. The environment variables they
read (`PAW_HOST`, `PAW_USER`, `PAW_CLIENT_ID`, ...) are documented in
[examples/README.md](../examples/README.md).
