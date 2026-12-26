# Reviewing local rules

Choose a mode separately for every resource. Interactive setup asks for a policy. Pressing Enter or omitting a policy in automation selects `review`, which holds new work for review. `--policy generic` explicitly selects a baseline when permitted. You may also use `sjobs policy init --selection generic --yes` before attaching sources. The baseline requires mode selection on mixed hosts, uses supervised dispatch by default, disables surplus and sets a one-minute monitoring floor. It supplies no site allocation or quota information.

## Work through one document

Replace the paths and example restrictions with approved values for your target. Keep documents and rules outside synced projects.

```sh
export SJOBS_TARGET=lab
sjobs policy add guide --file /path/to/usage.md
sjobs policy read guide --json
sjobs policy read guide --json | sjobs ask --task policy
```

Alternatively use `--url https://research.example.org/usage` for a public HTTPS document, `--repo owner/repository --file docs/usage.md --ref main` for public GitHub content, or `--repo /trusted/checkout --file AGENTS.md --ref HEAD` for a locally checked out Git guide. Git reads committed versions and records the resolved commit. For a blocked page or a private site, import an authorized local copy. Text, Markdown, HTML, DOCX and text-based PDFs (with `pdftotext`) are supported up to 4 MiB. Check the original, especially tables or scanned pages.

Compare the suggested rules to each source. Document obligations outside the schema separately and have the researcher handle them before proceeding. For example, a serial-only queue with a one-hour cap might use this `rules.json`.

```json
{
  "allow_direct": false,
  "allow_shell": false,
  "max_cpus": 1,
  "max_gpus": 0,
  "max_memory_mib": 2048,
  "max_minutes": 60,
  "max_array_tasks": 10,
  "max_concurrent": 2,
  "min_poll_seconds": 120,
  "partitions": ["short"]
}
```

A trusted human supplies the current digest from `policy read` and approves the specific interpretation.

```sh
sjobs policy approve guide --digest REVIEWED_SHA256 --rules /path/to/rules.json \
  --reference 'Usage guide, section 2' --yes
sjobs policy validate
sjobs policy check --mode slurm --partition short --cpus 1 --mem 1G --time 5
sjobs policy show
```

### How decisions work

- Target limits from `init --limits FILE` and reviewed sources combine using the smallest cap, longest polling interval, intersections of allowed lists and all applicable permission checks. An explicit denial prevails. `max_concurrent` applies to one array. Account-wide limits require the scheduler.
- Other switches are `allow_slurm`, `allow_interactive` (allocations and steps), `allow_sync`, `allow_network` and `allow_surplus`. Surplus requires an explicit target opt-in and CPU, memory and time caps. Denying network permits only network-disabled Docker-compatible jobs. The `accounts` and `runtimes` lists restrict job requests. See [isolation](security.md) for runtime choices. Unspecified keys add no constraint. Unknown keys are rejected.
- Adding a source selects review. Approve every source. An attached policy cannot be waived by switching to generic. Use `sjobs policy refresh guide` then `sjobs policy diff guide` to compare the extracted text to the approved copy. Refresh is explicit. Expiry (default 30 days, configurable via `init --valid-days`), changed text or a failed refresh pauses new work until resolved. You can still inspect or cancel work with appropriate access.
- The digest covers extracted text. Extraction and translation can miss obligations. Validate usage agreements, data location, retention, licensing, shared-storage and monitoring restrictions with your administrator. Documents and model suggestions are evidence only. The CLI checks structured fields and cannot enforce arbitrary prose.
