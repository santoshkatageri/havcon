# Contributing to HavCon

Thanks for your interest. This is an early-stage project; small, focused pull requests are easiest to review.

## Development setup

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
pytest -q
python -m src.demo   # offline end-to-end demo, no cluster or API keys needed
```

The default test suite runs fully offline. Tests marked `integration` need a real Postgres with
`pgmq` (see the README and `scripts/run_integration_tests.sh`).

## Pull requests

- Branch off `main` and keep one logical change per PR.
- Every bug fix needs a regression test; every new behaviour needs a test.
- Do not commit credentials. `.env` is git-ignored; use `.env.example` and `manifests/base/secret.example.yaml` as templates.
- Document user-visible behaviour in the README or `docs/`, and only describe what the code actually does.

## Reporting bugs

Open a GitHub issue with the HavCon version or commit, how you ran it (simulated or real backends), and the relevant logs with any tokens removed.
