# Seedbox / Linux Install

This guide covers installing Upload Assistant on a Linux box or seedbox where you do not have root access.

## What this installer does

The bundled installer script:

1. Installs `pyenv` if needed.
2. Installs Python `3.15.0` by default. Python 3.14 is still supported.
3. Uses the current checkout if you pass `--ua-dir`, or clones/updates Upload Assistant in `~/tools/ua` by default.
4. Creates `.venv`.
5. Installs the base dependencies from `requirements.txt`.
6. Creates `run-ua.sh` for easier execution.

## Quick start

From a Linux shell:

```bash
git clone https://github.com/wastaken7/Upload-Assistant.git
cd Upload-Assistant
chmod +x scripts/install-seedbox.sh
./scripts/install-seedbox.sh --ua-dir "$PWD"
```

If you just want the installer to create or update a separate checkout in `~/tools/ua`, omit `--ua-dir "$PWD"`.

## Options

```text
--ua-dir PATH           Installation directory (default: ~/tools/ua)
--python VERSION        Python version for pyenv (default: 3.15.0)
--skip-pyenv-install    Fail instead of installing pyenv automatically
--force-update          Recreate .venv and reinstall packages
-h, --help              Show this help
```

## Requirements

These commands should already exist on the seedbox:

```bash
bash --version
git --version
```

To build Python with `pyenv`, many providers also need common build tooling already installed, such as:

```bash
gcc --version
make --version
```

If your provider compiled the host without the required development libraries, Python modules such as `_sqlite3` may still be unavailable. In that case, the fix is on the provider side, not in Upload Assistant.

## Running Upload Assistant

After installation:

```bash
cd /path/to/your/ua/checkout
./run-ua.sh "/path/to/content" --trackers yourtracker
```

If you prefer the raw environment:

```bash
cd /path/to/your/ua/checkout
source .venv/bin/activate
python upload.py "/path/to/content" --trackers yourtracker
```

## Updating

Run the installer again from your checkout, with the same `--ua-dir` you installed with:

```bash
./scripts/install-seedbox.sh --ua-dir "$PWD"
```

If you installed into the default `~/tools/ua`, omit `--ua-dir`.

An existing `.venv` on Python 3.14 or newer is kept. To move it to the default Python version, rerun the installer with `--force-update`.

Or update manually:

```bash
cd /path/to/your/ua/checkout
git pull --ff-only
source .venv/bin/activate
pip install -U pip
pip install -r requirements.txt
```

PyMuPDF now comes from the `pymupdf-lite` package. If `pip show pymupdf` still finds the old `pymupdf` package in your `.venv`, remove it and reinstall `pymupdf-lite`. Both packages install the same `pymupdf` module, so the uninstall also removes files that `pymupdf-lite` needs. The installer script does this for you.

```bash
pip uninstall -y pymupdf
pip install --force-reinstall --no-deps "$(grep -E '^pymupdf-lite==' requirements.txt)"
```

## Notes about `local_path` / `remote_path`

`local_path` and `remote_path` are only path-mapping settings for torrent client integration.

They do not install UA remotely and they do not move Upload Assistant execution to another machine. If you want the heavy work to run on a remote file-hosting box, run UA on that machine directly or use the Web UI there and control it remotely.
