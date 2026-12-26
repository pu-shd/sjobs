# Running experiments

## Connect once

Use Python 3.11 or later locally. Each SSH target needs Python 3.9+ on the noninteractive PATH and on compute nodes. Use OpenSSH and install rsync at both ends for transfers. The target needs no sjobs installation. For a site that allows connection sharing, adapt this entry in `~/.ssh/config`.

```sshconfig
Host cluster
    HostName login.example.org
    ControlMaster auto
    ControlPath ~/.ssh/sjobs-%C
    ControlPersist 10m
    ForwardAgent no
```

Protect `~/.ssh` with mode 0700. Connect yourself with `ssh cluster`, complete any required authentication, verify the host and leave that terminal open. Check with `ssh -O check cluster`. Use the same alias in sjobs. A missing master stops the request. Restore the connection manually, then check job status before retrying a submission.

## Choose where work runs

| Host role | Mode | What happens |
| --- | --- | --- |
| Shared login | `slurm` (default) | Runs lightweight management commands and submits compute to Slurm |
| Dedicated or local computer | `direct` | Starts a supervised process on that exact computer |
| Dedicated computer with scheduler access | `both` | Requires an explicit mode for each run |

Confirm the exact direct identity in the human session with `python3 -c 'import socket; print(socket.gethostname())'`. Use dedicated absolute paths without spaces, shell variables or symlinks. Slurm needs the same workdir on compute nodes.

```sh
sjobs init lab --host lab-box --identity lab-box.example.org --mode both \
  --workdir /scratch/project/lab --policy review
sjobs doctor -t lab --security --containers
sjobs policy show -t lab
```

[Review site policy](policies.md) before transferring or running. The first target becomes the default. Prefer `-t NAME` for each operation, or set `SJOBS_TARGET`. Use `sjobs targets` to check. To import a trusted legacy file add `--from-env cluster.env` to init. Only literal `SLURM_HOST`, `SLURM_ACCOUNT` and `REMOTE_PROJECT_DIR` fields are read. Supply `--remote-user NAME` for a literal `$USER` in that path.

```sh
sjobs resources --json
sjobs discover -t lab --nodes
sjobs sync up -t lab --dir ./study
sjobs sync up -t lab --dir ./study --yes
sjobs recommend -t lab --mode direct --serial --live
sjobs run -t lab --mode direct --time 5 --mem 1G --yes -- python3 study.py
sjobs run -t lab --mode slurm --time 5 --mem 1G --yes -- python3 study.py
```

These last two commands launch separate experiments. A queue failure never triggers a direct run. Inventory is a snapshot. Confirm resource ownership, allocations and quotas independently. `resources` and `status --all` contact configured targets until a connection fails.

### Files and results

Upload from a dedicated project to a new or empty directory. The first upload pairs it to that configuration using `.sjobs/owner`. Continue syncing through the same alias. Verify the source tree manually. A preview reports counts or a new directory. Transfers skip dotfiles, links, devices, logs, several credential patterns, databases ending in .db, node_modules, build and __pycache__. Uploads exclude results. Downloads copy only results. Matching files can be overwritten. No files are deleted. Use separate workdirs for independent runs and avoid editing files while queued.

Write job artifacts using the environment variable provided inside each job.

```python
import os
from pathlib import Path

output = Path(os.environ["SJOBS_RESULTS"])
(output / "summary.txt").write_text("finished\n")
```

Native jobs get `results/JOB_ID/`. Containers see `/results`. Slurm stdout and stderr use `results/JOB_ID.out` and `.err`. For an array task substitute `ARRAYID_INDEX`. Direct IDs begin with `d-`. Retrieve with `sjobs sync down -t lab --dir ./study --yes`.

### Scheduler options

Each job requests one node and one task. Defaults are one CPU, 1 GiB total memory and ten minutes. Use integer minutes or `[D-]HH:MM:SS` rounded up. For sweeps, read `SLURM_ARRAY_TASK_ID` in your program. Keep serial workloads at one CPU. Specify account, partition, GPU type and QoS only when appropriate.

```sh
sjobs submit -t lab --array '0-19%4' --serial --time 15 -- python3 sweep.py
sjobs submit -t lab --gpus 1 --mem 16G --cpus 4 --time 01:00:00 -- python3 train.py
sjobs submit -t lab --dependency afterok:1234 -- python3 summarize.py
```

These perform `sbatch --test-only` before submission. Add `--yes` to apply. `--dry-run` skips all scheduler calls. For short interactive steps, `sjobs alloc -t lab --time 10 --yes` holds a Slurm job. Use `sjobs watch -t lab JOB_ID --until running`, `sjobs exec -t lab JOB_ID --yes -- python3 check.py` and release promptly with `sjobs cancel -t lab JOB_ID --yes`. `sjobs resize -t lab JOB_ID --time 5 --yes` requests a pending job time change.

### Monitoring

```sh
sjobs history -t lab
sjobs status -t lab JOB_ID
sjobs watch -t lab JOB_ID --max-minutes 30
sjobs logs -t lab JOB_ID --err -n 20
sjobs stats -t lab JOB_ID
sjobs explain -t lab JOB_ID --json
```

Keep the returned ID. History stores the most recent 200 local receipts per target. Watch polls at most once a minute, respects longer policy intervals and stops when its budget expires. Avoid tight loops around diagnostic commands. A watch timeout leaves the job running. Accounting can lag. For pending jobs, check the scheduler reason first. `usage` reports your [sshare](https://slurm.schedmd.com/sshare.html) data and `priority JOB_ID` queries [sprio](https://slurm.schedmd.com/sprio.html). These factors depend on site configuration. A priority score alone cannot predict a start time.

### Surplus capacity

Only use this on an explicitly authorized Linux machine with spare CPUs and memory. A local demonstration on such a machine starts from a clean workdir containing a checkpointable script. Save limits outside the project.

```sh
printf '%s\n' '{"allow_surplus":true,"max_cpus":1,"max_memory_mib":512,"max_minutes":10}' > ../spare.json
sjobs init spare --host local --mode direct --policy generic --limits ../spare.json
sjobs run -t spare --surplus --reserve-cpus 2 --reserve-mib 2048 --mem 512M --yes -- python3 sweep.py
sjobs reclaim -t spare --yes
sjobs reclaim -t spare --resume --yes
```

Surplus jobs are low-priority CPU-only native processes. Admission and monitoring sample system load and available memory. Reclaim suspends new surplus work in that workspace and signals existing surplus monitors to terminate their jobs. Resume permits new submissions. Restart from checkpoints yourself. Reservations coordinate sjobs processes in a single workdir. See [limits of enforcement](security.md).
