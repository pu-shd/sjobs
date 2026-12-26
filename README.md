# sjobs

**Slurm, Standalone, and Surplus Resource Utilization Utility**

Run an experiment from your laptop, send it to a Slurm queue, or use a dedicated machine. Keep a job ID, check why a job is waiting and bring results home. The CLI works without an AI account.

## Install

**macOS** with Homebrew

```sh
brew install pu-shd/tap/sjobs
```

**Linux or WSL 2** with Python 3.11+ and curl

```sh
curl -fsSL https://github.com/pu-shd/sjobs/releases/latest/download/install.py | python3 -I -
export PATH="$HOME/.local/bin:$PATH"
```

The installer executes release code and checks the archive's SHA-256. You can also [inspect and install a pinned release](docs/development.md). Run `sjobs update --check` to check for updates and `sjobs update` to upgrade.

## Try a local experiment

```sh
mkdir -p sjobs-demo && cd sjobs-demo
printf '%s\n' 'print("Hello from my experiment")' > hello.py
sjobs init laptop --host local --mode direct --policy generic
sjobs run -t laptop --time 2 --yes -- python3 hello.py
sjobs status -t laptop
```

Use the returned ID in `sjobs logs -t laptop JOB_ID`. Direct jobs write under `results/`. Local native programs have your account permissions.

## Send it to Slurm

[Open a shared SSH session](docs/operations.md#connect-once) in another terminal. Replace `cluster` with your SSH alias and the path with a new project directory on shared storage. From the demo directory, after checking your site's rules, run

```sh
sjobs init queue --host cluster --mode slurm --workdir /scratch/project/demo --policy generic
sjobs doctor -t queue
sjobs sync up -t queue --yes
sjobs run -t queue --time 2 -- python3 hello.py
sjobs run -t queue --time 2 --yes -- python3 hello.py
```

The first run asks Slurm to validate the request. The second submits it. Use `--dry-run` for an offline plan. Add `--account NAME` if required. Follow with `sjobs watch -t queue JOB_ID`, `sjobs logs -t queue JOB_ID` and `sjobs sync down -t queue --yes`.

Use `slurm` on shared login hosts. For a dedicated computer that can also submit to Slurm, configure [both modes](docs/operations.md#choose-where-work-runs). Each run requires a choice. Surplus CPU work requires explicit permission and limits.

## Get help from an assistant

```sh
sjobs explain -t queue JOB_ID --json | sjobs ask
sjobs skill install --agent claude --yes
```

The first command builds a prompt locally. Review and redact it before pasting into ChatGPT, Claude or Gemini. The optional [agent skill](SKILL.md) also supports Codex and Gemini CLI. Try asking *“Check my site's policy, explain why my job is pending and suggest the smallest useful change. Show me the plan before submitting.”*

[Operations and examples](docs/operations.md) · [Policy review](docs/policies.md) · [Agents, APIs and Ollama](docs/assistant.md) · [Isolation and access](docs/security.md) · [Development](docs/development.md)

[Prior art and acknowledgments](docs/prior-art.md)
