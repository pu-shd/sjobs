# Access and isolation

## Choose the boundary first

Keep credentials, SSH control sockets, configuration and approval decisions with a trusted operator on the workstation. The CLI is a user tool. Anyone with arbitrary command execution under your account can bypass its workflow, alter settings or call the scheduler directly. A flag such as `--yes` records intent at invocation and provides no independent authentication.

- For an untrusted assistant, give it sanitized reports only. Alternatively expose a narrow broker that permits specific read operations or a fixed recipe, with no general shell, arbitrary arguments, file writes, credential access or engine socket. Keep the broker outside the agent environment.
- Use a disposable VM or an offline container for untrusted experiments. Review [Docker sandbox security](https://docs.docker.com/sandboxes/security/) and [Kiri runtime security](https://docs.runkiri.com/kiri-runtime/security/). Check the actual Docker context and daemon, including environment overrides. Engine access itself can allow host changes.
- Use separate SSH identities and server-side restrictions where possible. Trust your SSH configuration, installed tools and target. The worker runs as your user over an existing master. Do not send confidential data to untrusted resources. Keep workdirs private and avoid shared writable directories.
- For experienced operators, `sjobs shell -t lab --full` opens an interactive shell after a typed confirmation for that target. This grants the ordinary account's full permissions for the session, including the ability to bypass client controls. Site restrictions still apply. Use `allow_shell: false` in JSON rules to disable this command.

## Try an offline container

Use a trusted local engine. `sandbox inspect` reports the pinned Linux image. Stage it once on a machine where pulls are allowed.

```sh
sjobs sandbox inspect
image=$(sjobs sandbox inspect --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["image"])')
docker pull "$image"
sjobs sandbox test --yes
sjobs sandbox run --yes -- python3 -c 'print("offline")'
```

The probe checks identity, capabilities, no-new-privileges, seccomp, read-only root, network interfaces, engine socket, SSH agent and cgroup limits. It expects Linux containers with cgroup v2. This disposable environment uses no project mounts. It does not isolate the agent that issued the command. Use `--engine podman` or `--engine kiri` for a compatible engine. Kiri requires the Docker context named `kiri`.

## Package the workload

Run `sjobs image build ./context --tag study:1 --yes` only on a reviewed Dockerfile and .dockerignore in a small dedicated directory. A build executes code and can contact registries. For direct CPU jobs, pre-stage a trusted, digest-pinned image on the execution machine.

```sh
sjobs run -t laptop --runtime docker --image "$image" --mem 512M --yes -- python3 hello.py
```

Docker, Podman and Kiri jobs use read-only project access at `/work`, a writable per-job `/results`, a temporary filesystem, resource limits, no automatic pulls and no network unless explicitly enabled. The project mount includes all files present, even dotfiles and earlier results. Never mount your home or a tree containing secrets.

With Colima or another VM, choose a dedicated project directory shared with the VM, such as a subdirectory under your home. A macOS temporary directory can be invisible to the engine. The [bind mount](https://docs.docker.com/engine/storage/bind-mounts/) must exist on the engine host and the container user must be able to write the results directory. Check job stderr for missing bind paths or permission errors. Keep private directories outside the mount.

For Apptainer, build or convert offline from compute workloads on an authorized staging system. Use `sjobs image convert study.sif --source "$image" --yes` where Apptainer can pull. Confirm provenance and `sjobs image verify study.sif --sha256 HEX`. Stage on approved shared storage. Supply the digest and acknowledge site networking.

```sh
sjobs run -t queue --runtime apptainer --image /shared/images/study.sif \
  --sha256 HEX --network -- python3 hello.py
```

Apptainer uses a clean environment, containment and explicit mounts. Check site [bind settings](https://apptainer.org/docs/user/main/bind_paths_and_mounts.html) and [network policy](https://apptainer.org/docs/user/main/networking.html). GPU requests add `--nv`. Native and Apptainer jobs can reach the host network. Image and file digests detect content changes at check time. Protect against concurrent replacement separately.

## Limits and data handling

Native programs are trusted code. Direct jobs use a detached monitor and process group, a wall timer, Linux CPU affinity and per-process virtual memory limits. CPU and memory on macOS are advisory. Process groups cannot contain programs that intentionally escape. Login cleanup or a reboot can kill the supervisor. Inspect stale jobs before reusing resources. Use scheduler or operating system controls for enforceable quotas.

Direct NVIDIA jobs require explicit indices such as `--gpus 1 --gpu-ids 0`. A sampled idle device and visibility mask cannot ensure exclusive access. Other processes, workdirs and users may race. Virtual memory can exceed physical memory with accelerators. Test an appropriate limit first. Interpret CPU and RSS statistics with care, especially for containers where the monitor observes the engine client.

Keep secrets out of arguments, environment files in projects, logs and prompts. Scheduler scripts, process listings, submissions and results can contain your inputs. Transfers use exclusions as a precaution. They cannot recognize every secret. Review files before uploading and treat downloaded outputs and policy sources as untrusted. Use approved target-side credential mechanisms only.
