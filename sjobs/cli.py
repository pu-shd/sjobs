"""Command line and JSON interface for humans, scripts and agents."""

from __future__ import annotations

import argparse
import json
import re
import secrets
import socket
import subprocess
import sys
import unicodedata
from pathlib import Path

from . import __version__, config, jobs, policy, transport
from .config import Error, name, require


class Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs["allow_abbrev"] = False
        super().__init__(*args, **kwargs)

    def error(self, message):
        # Errors may contain the rejected value, including credentials or job payloads.
        field = re.search(r"argument (--?[a-zA-Z0-9_-]+)", message)
        hint = " for " + field[1] if field else ""
        raise Error("Invalid arguments" + hint + ". See " + self.prog + " --help")


def resources(p):
    p.add_argument("--mode", choices=config.MODES, help="Required for hybrid targets")
    p.add_argument("--cpus", type=int, default=1)
    p.add_argument("--mem", default="1G", help="Total per job, e.g. 512M or 8G")
    p.add_argument("--time", default="10", help="Minutes or [D-]HH:MM:SS")
    p.add_argument("--gpus", type=int, default=0)
    p.add_argument("--gpu-ids", help="Direct only, comma-separated device indices")
    p.add_argument("--gpu-type", help="Slurm GRES type")
    p.add_argument("--serial", action="store_true")
    p.add_argument("--array", help="Slurm array, e.g. 0-99%%8")
    p.add_argument("--job-name", default="experiment")
    for flag in ("account", "partition", "qos", "dependency", "constraint"):
        p.add_argument("--" + flag)
    p.add_argument("--runtime", choices=config.RUNTIMES, default="native")
    p.add_argument("--image", help="Absolute SIF file or digest-pinned OCI image")
    p.add_argument("--sha256", help="SIF digest")
    p.add_argument(
        "--pin",
        action="append",
        default=[],
        metavar="FILE=SHA256",
        help="Check input file contents on the execution host",
    )
    p.add_argument("--network", action="store_true", help="Accept host or runtime network access")
    p.add_argument("--surplus", action="store_true", help="Yield on CPU or memory pressure")
    p.add_argument("--reserve-cpus", type=int, default=1)
    p.add_argument("--reserve-mib", type=int, default=1024)


def parser():
    p = Parser(
        prog="sjobs",
        description="Manage research jobs on Slurm and authorized direct hosts.",
        epilog="Global flags can follow commands. Put the workload after --. Try sjobs run --help.",
    )
    p.add_argument("--version", action="version", version=__version__)
    p.add_argument("--target", "-t", help="Saved target (defaults to SJOBS_TARGET or first configured)")
    p.add_argument("--json", action="store_true", help="One JSON object")
    p.add_argument("--yes", action="store_true", help="Apply a reviewed action")
    p.add_argument("--dry-run", action="store_true", help="Preview without applying changes")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(command, desc):
        return sub.add_parser(command, help=desc, description=desc)

    q = add("init", "Register a target in private user configuration")
    q.add_argument("alias")
    q.add_argument("--host", help="SSH config alias, or local")
    q.add_argument("--identity", help="Exact hostname for an approved direct target")
    q.add_argument("--workdir", help="Absolute project path on the target")
    q.add_argument("--mode", choices=["slurm", "direct", "both"], default="slurm")
    q.add_argument("--policy", choices=["generic", "review"])
    q.add_argument("--limits", type=Path, help="JSON rule file")
    q.add_argument("--valid-days", type=int, default=30)
    q.add_argument("--account")
    q.add_argument("--partition")
    q.add_argument("--profile", choices=config.PROFILES, default="supervised")
    q.add_argument("--remote-user", help="Literal remote username for a legacy $USER placeholder")
    q.add_argument("--from-env", type=Path, help="Import literal fields of an existing cluster.env")
    q.add_argument(
        "--replace", action="store_true", help="Replace an unbound target, invalidating its recipes"
    )
    add("history", "Show recent local submission receipts for the selected target")
    add("targets", "List saved targets and execution modes")
    for action in ("discover", "resources", "doctor"):
        q = add(
            action,
            {
                "discover": "Discover hardware, partitions, associations and QoS",
                "resources": "Compare hardware and scheduler inventory across targets",
                "doctor": "Check connectivity, runtimes and workdir",
            }[action],
        )
        q.add_argument("--nodes", action="store_true", help="Include per-node Slurm GPU inventory")
        q.add_argument("--containers", action="store_true")
        q.add_argument("--security", action="store_true")
    for command, desc in [
        ("run", "Plan or run a workload. Example: sjobs run --time 5 -- python3 study.py"),
        ("submit", "Plan or submit a Slurm workload after --"),
        ("authorize", "Approve exact request for automated reuse"),
        ("alloc", "Hold a Slurm allocation for exec"),
        ("recommend", "Review resource choices against target policy"),
    ]:
        q = add(command, desc)
        resources(q)
        if command == "recommend":
            q.add_argument(
                "--live", action="store_true", help="Compare a request with a fresh hardware snapshot"
            )
        q.add_argument("--recipe", required=command == "authorize", help="Named preapproved request")
    q = add("status", "List active Slurm and managed direct jobs")
    q.add_argument("job", nargs="?")
    q.add_argument("--all", action="store_true", help="Query every configured target")
    for action in ("watch", "explain", "priority", "logs", "stats", "cancel", "exec", "resize"):
        q = add(
            action,
            {
                "watch": "Wait for a job",
                "explain": "Explain scheduler evidence",
                "priority": "Inspect job priority factors",
                "logs": "Read a bounded tail of a managed job log",
                "stats": "Report accounting or direct process statistics",
                "cancel": "Cancel an exact job ID",
                "exec": "Run a command inside a running Slurm allocation",
                "resize": "Change a pending Slurm time limit",
            }[action],
        )
        q.add_argument("job")
        if action == "watch":
            q.add_argument("--max-minutes", type=int, default=60)
            q.add_argument("--interval", type=int, default=60)
            q.add_argument("--until", choices=["running", "finished"], default="finished")
        if action == "logs":
            q.add_argument("-n", "--lines", type=int, default=40)
            q.add_argument("--err", action="store_true")
        if action == "resize":
            q.add_argument("--time", required=True)
        if action == "exec":
            q.add_argument("--timeout", type=int, default=300)
    add("usage", "Inspect your own Slurm account shares")
    q = add("reclaim", "Suspend new surplus work and ask ongoing surplus monitors to yield")
    q.add_argument("--resume", action="store_true")
    q = add("sync", "Additively transfer a project or results over SSH")
    q.add_argument("direction", choices=["up", "down"])
    q.add_argument("--dir", default=".")
    q = add("shell", "Open a human-confirmed interactive session with full account access")
    q.add_argument("--full", action="store_true", required=True)
    q = add("policy", "Review source documents, rules and resource decisions")
    sp = q.add_subparsers(dest="operation", required=True)
    for op in ("init", "show", "validate", "explain", "add", "read", "refresh", "diff", "approve", "check"):
        r = sp.add_parser(op)
        if op in ("add", "read", "refresh", "diff", "approve"):
            r.add_argument("source")
        if op == "init":
            r.add_argument("--selection", choices=["generic", "review"], required=True)
            r.add_argument("--limits", type=Path)
        if op == "add":
            r.add_argument("--file")
            r.add_argument("--url")
            r.add_argument("--repo", help="Local checkout or public GitHub owner/repo, defaults to AGENTS.md")
            r.add_argument("--ref", default="HEAD")
        if op == "approve":
            r.add_argument("--digest", required=True)
            r.add_argument("--rules", required=True)
            r.add_argument("--reference", required=True)
        if op == "check":
            resources(r)
    add("install", "Install the downloaded archive into ~/.local/bin")
    add("update", "Check or upgrade using the installation manager")
    from . import extras, models

    models.options(add)
    extras.options(add)
    return p


def split(argv):
    before, tail = list(argv), []
    if "--" in before:
        i = before.index("--")
        tail = before[i + 1 :]
        before = before[:i]
    front = []
    rest = []
    i = 0
    while i < len(before):
        value = before[i]
        if value in ("--target", "-t"):
            require(i + 1 < len(before), "Missing target")
            front.extend([value, before[i + 1]])
            i += 1
        elif value in ("--yes", "--dry-run", "--json") or value.startswith("--target="):
            front.append(value)
        else:
            rest.append(value)
        i += 1
    return front + rest, tail


def init(a):
    legacy = config.legacy(a.from_env) if a.from_env else {}
    host = a.host or legacy.get("SLURM_HOST")
    require(host, "Provide --host local or a configured SSH alias")
    modes = ["slurm", "direct"] if a.mode == "both" else [a.mode]
    identity = a.identity or (socket.gethostname() if host == "local" and "direct" in modes else None)
    limits = policy.validate_rules(json.loads(a.limits.read_text()) if a.limits else {})
    require(1 <= a.valid_days <= 365, "Use a source validity of 1 to 365 days")
    selection = a.policy
    if not selection and sys.stdin.isatty() and not a.json and not a.dry_run:
        selection = (
            input(
                "Usage rules: enter review for a URL, local document or Git guide, or generic for conservative defaults [review] "
            ).strip()
            or "review"
        )
    chosen = a.workdir or legacy.get("REMOTE_PROJECT_DIR") or (str(Path.cwd()) if host == "local" else None)
    if a.remote_user:
        require(a.from_env and not a.workdir, "Use --remote-user only with --from-env and a legacy workdir")
        chosen = re.sub(r"\$(?:USER\b|\{USER\})", name(a.remote_user, "remote username"), chosen or "")
    t = config.validate(
        {
            "name": name(a.alias),
            "host": host,
            "identity": identity,
            "modes": modes,
            "workdir": chosen,
            "profile": a.profile,
            "limits": limits,
            "selection": selection or "review",
            "sources": [],
            "valid_days": a.valid_days,
            "account": a.account or legacy.get("SLURM_ACCOUNT"),
            "partition": a.partition,
            "token": secrets.token_hex(16),
        }
    )
    previous = config.settings()["targets"].get(t["name"])
    if previous:
        require(
            a.replace and a.yes and not previous["sources"],
            "Use a fresh alias for a reviewed resource, or --replace --yes for a target without sources",
        )
        if previous["host"] == host and previous["workdir"] == chosen:
            t["token"] = previous["token"]
    if not a.dry_run:
        config.save_target(t["name"], t, a.replace)
    return {**policy.effective(t), "modes": modes, "profile": t["profile"], "saved": not a.dry_run}


def overview(t, a):
    if a.cmd == "status":
        return jobs.state(t, "status", a.job)
    data = transport.call(
        t, "doctor" if a.cmd == "doctor" else "discover", modes=t["modes"], nodes=a.nodes, timeout=100
    )
    data.update(target=t["name"], modes=t["modes"])
    if a.cmd == "doctor":
        required = {"sbatch", "squeue", "scancel", "sinfo"} if "slurm" in t["modes"] else set()
        data["missing_commands"] = sorted(required - set(data["tools"]))
        if data["missing_commands"]:
            data["exit"] = 1
    if a.security:
        data["security"] = {
            "profile": t["profile"],
            "ssh": "existing master only" if t["host"] != "local" else "local",
            "pinned_identity": bool(t.get("identity")),
            "policy": policy.effective(t),
        }
    if a.containers:
        data["container_commands"] = [tool for tool in data["tools"] if tool in config.RUNTIMES]
    return data


def execute(a, argv):
    if a.cmd not in ("run", "submit", "authorize", "alloc", "exec", "sandbox", "recommend"):
        require(not argv, "Unexpected workload arguments")
    if a.cmd == "init":
        return init(a)
    if a.cmd == "targets":
        conf = config.settings()
        return {
            "default": conf["default"],
            "targets": [
                {k: t[k] for k in ("name", "host", "modes", "profile")} for t in conf["targets"].values()
            ],
        }
    if a.cmd in ("ask", "skill", "sandbox", "image"):
        from . import extras, models

        return models.respond(a) if a.cmd == "ask" else extras.handle(a, argv)
    if a.cmd == "resources" or (a.cmd == "status" and a.all):
        require(not a.target and not getattr(a, "job", None), "Use a single target when querying a job ID")
        items = []
        for key in config.settings()["targets"]:
            try:
                items.append(overview(config.target(key), a))
            except Error as exc:
                items.append({"target": key, "error": str(exc)})
                if exc.code == 3:
                    break
        return {"results": items, "exit": 1 if any("error" in row for row in items) else 0}
    t = config.target(a.target)
    if a.cmd == "history":
        return {"target": t["name"], "receipts": jobs.receipts(t)}
    if a.cmd in ("doctor", "discover", "status"):
        return overview(t, a)
    if a.cmd == "policy":
        if a.operation == "init":
            if a.dry_run:
                return {"would_select": a.selection}
            require(a.yes, "Confirm the selected policy with --yes")
            return policy.choose(t, a.selection, a.limits)
        if a.operation in ("show", "validate", "explain"):
            result = policy.effective(t)
            if a.operation == "validate":
                result["exit"] = 2 if result["needs_review"] else 0
            return result
        if a.operation == "check":
            return jobs.plan(t, a, [])
        if a.operation in ("add", "refresh", "approve") and a.dry_run:
            return {"would": a.operation, "source": a.source}
        if a.operation == "approve":
            require(a.yes, "Review source and rules, then approve with --yes")
        return policy.change_source(t, a)
    if a.cmd in ("run", "submit", "alloc", "recommend", "authorize"):
        if a.cmd == "submit":
            require(a.mode != "direct", "Use run for a direct job")
            a.mode = "slurm"
        return jobs.plan(t, a, argv)
    if a.cmd == "sync":
        policy.guard(t, action="sync")
        return transport.sync(t, a.direction, a.dir, a.yes and not a.dry_run)
    if a.cmd == "shell":
        require(not a.json, "Full access requires a terminal")
        policy.guard(t, action="shell")
        return {"exit": 0 if a.dry_run else transport.shell(t)}
    if a.cmd == "reclaim":
        require("direct" in t["modes"], "Direct mode required")
        policy.guard(t, action="run" if a.resume else "cancel")
        if not a.yes or a.dry_run:
            return {"would": "resume" if a.resume else "suspend", "applied": False}
        return transport.call(t, "reclaim", resume=a.resume)
    if a.cmd == "watch":
        return jobs.watch(t, a)
    job = getattr(a, "job", None)
    extra: dict = {}
    if job:
        config.job_id(job)
    if a.cmd == "logs":
        require(1 <= a.lines <= 2000, "Use 1-2000 lines")
        extra.update(lines=a.lines, err=a.err)
    if a.cmd in ("cancel", "exec", "resize"):
        d = policy.guard(t, action="interactive" if a.cmd == "exec" else a.cmd)
        if a.cmd == "resize":
            minutes = config.minutes(a.time)
            require(minutes <= d["rules"].get("max_minutes", 525600), "Time exceeds policy")
            extra["updates"] = {"TimeLimit": str(minutes)}
        if a.cmd == "exec":
            require(
                1 <= a.timeout <= 86400 and job and job.isdigit(),
                "Use a numeric allocation and 1-86400 seconds",
            )
            require(
                d["rules"].get("allow_slurm", True)
                and d["rules"].get("allow_network", True)
                and "native" in d["rules"].get("runtimes", ["native"]),
                "Native steps prohibited by policy",
            )
            extra.update(argv=jobs.safe_args(argv), timeout=a.timeout)
        if not a.yes or a.dry_run:
            return {"would": a.cmd, "job_id": job, "applied": False, "updates": extra.get("updates")}
    return jobs.state(t, a.cmd, job, **extra)


def clean(value):
    if isinstance(value, str):
        return "".join(ch for ch in value if ch in "\n\t" or not unicodedata.category(ch).startswith("C"))
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()}
    return value


def render(value, indent=""):
    if isinstance(value, dict):
        lines = []
        for k, v in value.items():
            if v in ([], {}, None) or k == "exit":
                continue
            title = k.replace("_", " ")
            if isinstance(v, dict | list):
                lines.append(indent + title + "\n" + render(v, indent + "  "))
            else:
                lines.append(indent + f"{title}: {v}")
        return "\n".join(lines)
    if isinstance(value, list):
        if any(
            isinstance(item, dict) and any(isinstance(v, (list, dict)) for v in item.values())
            for item in value
        ):
            return "\n".join(render(item, indent) for item in value)
        if all(isinstance(item, dict) for item in value):
            return "\n".join(
                indent + "  ".join(f"{key}={val}" for key, val in item.items() if val is not None)
                for item in value
            )
        return indent + ", ".join(map(str, value))
    return indent + str(value)


def main(argv=None):
    raw = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in raw[: raw.index("--") if "--" in raw else len(raw)]
    try:
        tokens, tail = split(raw)
        operation = next((i for i, x in enumerate(tokens) if x not in ("--json", "--dry-run")), None)
        if operation is not None and tokens[operation] in ("install", "update"):
            require(not tail, "No workload arguments allowed here")
            tokens.insert(0, tokens.pop(operation))
            from . import updater

            return updater.entry(tokens)
        a = parser().parse_args(tokens)
        result = clean(execute(a, tail))
        if result.get("decision") in ("deny", "needs_review"):
            result["exit"] = 2
        code = result.get("exit", 0)
        if as_json:
            print(json.dumps(result, ensure_ascii=True, allow_nan=False))
        elif "text" in result:
            print(result["text"])
        else:
            print(render(result) or "No matching jobs")
        return code
    except Error as exc:
        message, code = str(exc), exc.code
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, UnicodeError) as exc:
        message, code = (
            f"Operation failed ({type(exc).__name__}). Check inputs, configuration and tool availability.",
            1,
        )
    except KeyboardInterrupt:
        message, code = "Interrupted", 130
    print(
        json.dumps({"error": message, "exit": code}) if as_json else "sjobs: " + message,
        file=sys.stdout if as_json else sys.stderr,
    )
    return code
