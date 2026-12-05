# Contributing to Upload Assistant

Thanks for helping. This page covers what a pull request needs to be merged and the rules that keep trackers from banning accounts.

## Before you start

- Open pull requests against the **`development`** branch of [wastaken7/Upload-Assistant](https://github.com/wastaken7/Upload-Assistant).
- For a new tracker, a large refactor or a change in behavior, open an issue first so the approach can be agreed before you write it.
- Keep each pull request to one change. Small, focused changes are reviewed faster.

## Setup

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

## Working with trackers and indexers

Trackers and indexers have strict rules against bots, and breaking them can get accounts banned: yours, and the accounts of the people who run the code you write.

- **Test with `--debug`.** It runs the whole process without uploading.
- **Read-only and minimal.** When you test against a live site, send only searches and detail lookups, one at a time, with pauses between them. Never upload, edit, delete, report or download torrents to test a change.
- **Use your own machine and account.** Send live requests from your own computer, with your own credentials, and only to sites where you have an account. Never send tracker requests through proxies, cloud services or remote AI tools, such as an assistant's web browsing or fetch features.
- **Reuse the existing code.** Build on the app's tracker classes and their request code and headers. Do not change the user agent to name or hint at a bot, script or AI tool.
- **Follow each site's rules.** Check the tracker's upload rules before you add or change how the app builds names, descriptions or categories for it.

## Secrets and privacy

- Never commit your config, cookies, API keys, passkeys or personal announce URLs.
- Never print them in logs, test output, issues or pull requests. Remove them from any log or screenshot you share.

## AI-assisted contributions

You may use AI tools, but you are responsible for everything you submit. Review and test the code yourself, and be ready to explain it. Do not add AI attribution, such as `Co-Authored-By` trailers or "Generated with" lines, to commits or pull requests.

## Reporting bugs

[Open an issue](https://github.com/wastaken7/Upload-Assistant/issues) with your operating system, installation method (published package, GitHub or Docker), the command or WebUI steps, and the relevant error output, with private details removed.
