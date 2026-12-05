# Setup

Upload Assistant needs Python 3.14 or newer. CI tests Python 3.14 and 3.15 on Ubuntu and Windows.

```bash
git clone https://github.com/wastaken7/Upload-Assistant.git
cd Upload-Assistant
git checkout development
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: source .venv/bin/activate
python -m pip install -r requirements.txt pytest pytest-asyncio ruff
```

See [Configuration file location](README.md#configuration-file-location) and [docs/configuration.md](docs/configuration.md) to set up a config for manual testing.

## Checks before opening a pull request

Run these from the repository root:

```bash
ruff check --fix
ruff format
python -m pytest -q
```

CI runs the same checks, plus a package build and, when Docker-related files change, a Docker build. A pull request with failing checks will not be merged.

### Dependencies

Dependencies are declared in `pyproject.toml` and locked in `uv.lock`. `requirements.txt` is generated from the lock file. If you change a dependency, regenerate both:

```bash
uv lock
uv export --format requirements-txt --no-hashes --no-emit-project --no-header --no-annotate --output-file requirements.txt
```

CI fails if `uv.lock` or `requirements.txt` is out of date.

## Commits

Use [Conventional Commits](https://www.conventionalcommits.org/):

```text
feat(trackers): add the Example tracker
fix(rtorrent): quote the download path in the load command
docs: explain seeding from a second client
test: cover season packs with missing episodes
```

Common types are `feat`, `fix`, `refactor`, `perf`, `test`, `docs`, `build` and `ci`. Add a scope in parentheses when the change belongs to one area.

## Tests

- Add or update tests in `tests/` for the behavior you change.
- Use **fictional** media titles, release groups, file names and other identifying details in fixtures. Do not copy real release names or identifiers from tracker results or MediaInfo output.
- Tests must not contact trackers, indexers or other live services. Mock the HTTP calls.

## Secrets and privacy

- Never commit your config, cookies, API keys, passkeys or personal announce URLs.
- Never print them in logs, test output, issues or pull requests. Remove them from any log or screenshot you share.

## Reporting bugs

[Open an issue](https://github.com/wastaken7/Upload-Assistant/issues) with your operating system, installation method (published package, GitHub or Docker), the command or WebUI steps, and the relevant error output, with private details removed.
