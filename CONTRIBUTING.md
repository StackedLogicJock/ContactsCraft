# Contributing to ContactsCraft

Thank you for your interest in contributing to **ContactsCraft**!

## License & Project Conventions
- ContactsCraft is dual-licensed under **MIT** ([LICENSE-MIT](LICENSE-MIT)) or **Apache-2.0** ([LICENSE-APACHE](LICENSE-APACHE)), at your option.
- By submitting a contribution, you agree that your work will be licensed under the same dual license.
- Please review [AGENTS.md](AGENTS.md), [PRIVACY.md](PRIVACY.md), and [SECURITY.md](SECURITY.md) before opening a pull request.

## Local Development Setup

### Backend (`bridge/`)
Requires Python 3.9+ (3.11+ recommended):
```bash
python3 -m venv bridge/.venv
bridge/.venv/bin/pip install -r bridge/requirements.txt
bridge/.venv/bin/uvicorn bridge.server:app --host 127.0.0.1 --port 8765
```

### Frontend (`app/`)
Requires Node.js 18+:
```bash
cd app
npm install
npm run dev
```

Or run both together on macOS/Linux:
```bash
./start.sh
```

## Running Tests & Verification

Before opening a pull request, run both the backend test suite and the frontend build:

```bash
# Backend unit & API tests (synthetic data only)
bridge/.venv/bin/python -m unittest discover -s bridge/tests -v

# Frontend TypeScript check & production build
cd app && npm run build
```

## Contribution Guidelines
1. **Synthetic Data Only:** All tests and screenshots MUST use 100% synthetic/fake contact data and isolated temporary directories—never real contacts or `bridge/.state/`.
2. **Never Commit Secrets:** Never commit `.env`, `bridge/.state/`, `credentials.json`, `token.json`, `m365_token_cache.json`, or `.vcf`/`.csv` exports.
3. **Keep PRs Focused:** Keep changes scoped to a single bug or feature with clear commit messages and updated tests where applicable.
4. **Sync Safety:** Preserve 3-way baseline echo suppression, single-flight sync locking, `MASS_DELETE_THRESHOLD` guards, and automatic `.vcf` backup snapshots.
