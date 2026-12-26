# Install, restore or build

## Install from a release

Use Homebrew on a Mac or Python 3.11+ on a modern Linux distribution or WSL 2 with `/usr/bin/env -S`. Use the Linux filesystem for WSL projects and settings. The CLI has no third-party Python runtime dependencies. To inspect a specific version, download the assets in a fresh directory.

```sh
version=v0.1.2
base="https://github.com/pu-shd/sjobs/releases/download/$version"
curl -fLO "$base/sjobs.pyz"
curl -fLO "$base/sjobs.pyz.sha256"
shasum -a 256 -c sjobs.pyz.sha256
python3 -I sjobs.pyz install --dry-run
python3 -I sjobs.pyz install
export PATH="$HOME/.local/bin:$PATH"
sjobs --version
```

Use `sha256sum -c sjobs.pyz.sha256` on Linux if needed. Inspect `install.py` before using the shortcut. Trust in release assets depends on the publishing account and transport. The checksum detects corruption and is not an independent signature. The installer preserves an existing different executable. Updates are explicit. `sjobs update --check` queries Homebrew or the GitHub release API. `sjobs update` delegates to Homebrew or verifies a newer archive and self-tests it before atomic replacement. For a local archive use `sjobs update --file sjobs.pyz --sha256 HEX`. To uninstall, use `brew uninstall pu-shd/tap/sjobs` or remove the installed file in `~/.local/bin`. Keep a separate backup of your private configuration.

## Restore a workstation

No credentials or site settings are bundled. Restore OpenSSH configuration, keys and access separately. Restore approved documents, target data, remote workdirs, environment modules, images and any approved provider credentials according to local policy. The default configuration lives in `~/.config/sjobs`, honoring `XDG_CONFIG_HOME` or a private absolute `SJOBS_HOME` override. Preserve owner-only permissions (directories 0700, settings 0600), especially pairing tokens and cached source text. See [example.env](../example.env) for optional environment variables. No .env file is loaded. Check `sjobs targets`, reconnect manually, run `sjobs doctor --security` and refresh policies.

## Fresh checkout

Use Git, Make, Python 3.11+ and uv 0.14.0. Development packages live only in `.venv` and are pinned by uv.lock. Docker, docker-compose and a local Linux engine are required for container checks. On a Mac a running Colima instance works. Install ShellCheck and actionlint for static checks.

```sh
git clone https://github.com/pu-shd/sjobs.git
cd sjobs
uv sync --locked
make check
./build/sjobs.pyz --help
shellcheck tools/*.sh
actionlint
make docker-test
```

`make check` runs Ruff lint and formatting, mypy, pytest, a deterministic archive build and a packaged smoke test in a temporary home directory. `make format` applies automatic formatting locally. `make docker-test` builds the pinned image, tests offline installation, runs the sandbox probe and removes its own Compose project. Use `make build` before a standalone Docker build. The image defaults to an unprivileged CLI with no credentials.

CI uses Linux only. Check Homebrew locally on a Mac. Never commit actual settings, hostnames, user records or outputs. Live acceptance requires separately authorized resources. Use short hello-world jobs, verify status, logs and results, then clean up only the dedicated test directory.

## Release

Update the project and package versions together. Verify `uv sync --locked`, run all checks on the merged commit, then publish `build/sjobs.pyz`, `build/sjobs.pyz.sha256`, `build/install.py` and `SKILL.md` under the matching `vX.Y.Z` tag. Download and verify the public artifact. Copy `build/sjobs.rb` to `Formula/sjobs.rb` in [the tap](https://github.com/pu-shd/homebrew-tap) through a separate PR. Test installation and `sjobs update --check` through each manager.
