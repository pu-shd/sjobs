"""Ingest policy as data, keep reviewed rules separate from the untrusted source."""

from __future__ import annotations

import difflib
import hashlib
import io
import ipaddress
import json
import re
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree

from .config import MODES, RUNTIMES, Error, directory, lock, name, read, require, write

MAX_BYTES = 4_194_304
CAPS = {
    "max_cpus",
    "max_gpus",
    "max_memory_mib",
    "max_minutes",
    "max_array_tasks",
    "max_concurrent",
    "min_poll_seconds",
}
SWITCHES = {
    "allow_direct",
    "allow_slurm",
    "allow_surplus",
    "allow_sync",
    "allow_shell",
    "allow_network",
    "allow_interactive",
}
LISTS = {"partitions", "accounts", "runtimes"}
BASE = {"min_poll_seconds": 60, "allow_surplus": False}


def validate_rules(obj):
    require(isinstance(obj, dict), "Rules must be a JSON object")
    for key, value in obj.items():
        require(key in CAPS | SWITCHES | LISTS, "Unknown rule in policy")
        if key in CAPS:
            require(
                type(value) is int and (0 if key == "max_gpus" else 1) <= value <= 2**31 - 1, f"Invalid {key}"
            )
        if key in SWITCHES:
            require(type(value) is bool, f"Invalid {key}")
        if key in LISTS:
            require(isinstance(value, list) and all(name(x) for x in value), f"Invalid {key}")
            if key == "runtimes":
                require(all(x in RUNTIMES for x in value), "Unsupported runtime")
    return obj


def merge(left, right):
    result = left.copy()
    for k, v in validate_rules(right).items():
        if k not in result:
            result[k] = v
        elif k in CAPS:
            result[k] = (max if k == "min_poll_seconds" else min)(result[k], v)
        elif k in LISTS:
            result[k] = sorted(set(result[k]).intersection(v))
        else:
            result[k] = v and result[k]
    return result


def effective(t):
    rules = merge({**BASE, "allow_surplus": t["limits"].get("allow_surplus", False)}, t["limits"])
    pending = []
    sources = []
    if t["selection"] == "review" and not t["sources"]:
        pending.append("Add and review at least one policy source")
    for src in t["sources"]:
        item = read(source_path(t, src), {})
        approved = item.get("approved")
        if approved:
            rules = merge(rules, approved["rules"])
            sources.append({"source": src, "digest": approved["digest"], "reference": approved["reference"]})
        if not approved or item.get("digest") != approved["digest"]:
            pending.append(f"Review changes in {src}")
        if item.get("failed") or time.time() - item.get("fetched", 0) > t.get("valid_days", 30) * 86400:
            pending.append(f"Refresh {src}")
    return {
        "target": t["name"],
        "mode": t["selection"],
        "rules": rules,
        "sources": sources,
        "needs_review": pending,
    }


def evaluate(t, spec=None, action="run"):
    state = effective(t)
    r = state["rules"]
    violations = []

    def check(ok, why):
        if not ok:
            violations.append(why)

    if action != "cancel":
        check(t["profile"] != "observe", "Observe profile is read-only")
    else:
        check(t["profile"] != "observe", "Observe profile cannot cancel jobs")
    check(r.get("allow_" + action, True), f"Policy forbids {action}")
    if spec:
        mode = spec["mode"]
        check(
            mode in MODES and mode in t["modes"] and r.get("allow_" + mode, True),
            f"{mode} execution not authorized",
        )
        check(
            not spec.get("surplus") or (mode == "direct" and r.get("allow_surplus")),
            "Surplus work requires direct mode and owner opt-in",
        )
        check(not spec.get("network") or r.get("allow_network", True), "Network access denied")
        if r.get("allow_network") is False:
            check(
                spec["runtime"] in ("docker", "podman", "kiri"),
                "Network isolation cannot be guaranteed on this runtime",
            )
        for key in ("cpus", "gpus", "memory_mib", "minutes", "array_tasks"):
            limit = r.get("max_" + key)
            if limit is not None:
                check(spec.get(key, 1) <= limit, f"{key} exceeds {limit}")
        if "max_concurrent" in r:
            # This rule applies to concurrent tasks in a single array, never an account-wide guarantee.
            check(spec.get("concurrent", 1) <= r["max_concurrent"], "Array concurrency exceeds policy")
        for key, field in [("runtimes", "runtime"), ("partitions", "partition"), ("accounts", "account")]:
            if key in r and (mode == "slurm" or key == "runtimes"):
                check(spec.get(field) in r[key], f"Select an approved value for {field}")
        if spec.get("surplus"):
            check(
                all(k in r for k in ("max_minutes", "max_memory_mib", "max_cpus")),
                "Set explicit time, CPU and memory ceilings first",
            )
            check(
                spec["gpus"] == 0 and spec["runtime"] == "native",
                "Surplus supports CPU-only native processes",
            )
    decision = (
        "deny" if violations else "needs_review" if state["needs_review"] and action != "cancel" else "allow"
    )
    return {**state, "decision": decision, "violations": violations}


def guard(t, spec=None, action="run"):
    data = evaluate(t, spec, action)
    require(data["decision"] == "allow", "; ".join(data["violations"] + data["needs_review"]))
    return data


class Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "noscript"):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in ("style", "script", "noscript"):
            self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.parts.append(data.strip())


def extract(data, filename):
    require(0 < len(data) <= MAX_BYTES, "Document must be 1 byte to 4 MiB")
    if data.startswith(b"%PDF"):
        require(shutil.which("pdftotext"), "Install poppler for PDF support or provide text")
        p = subprocess.run(["pdftotext", "-", "-"], input=data, capture_output=True, timeout=15, check=False)
        require(p.returncode == 0 and len(p.stdout) <= MAX_BYTES, "Could not extract PDF text")
        data = p.stdout
    elif filename.lower().endswith(".docx"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            info = archive.getinfo("word/document.xml")
            require(info.file_size <= MAX_BYTES, "Word document too large")
            raw = archive.read(info)
            require(b"<!DOCTYPE" not in raw.upper(), "Unsupported document type")
            doc = ElementTree.fromstring(raw)
            return "\n".join("".join(node.itertext()) for node in doc.iter() if node.tag.endswith("}p"))
    value = data.decode("utf8", errors="replace")
    if re.search(r"(?i)<(?:html|!doctype html|body|article|div|p|h1)\b", value):
        html = Text()
        html.feed(value)
        value = "\n".join(html.parts)
    return value.strip()


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def website(url):
    parsed = urllib.parse.urlsplit(url)
    require(
        parsed.scheme == "https"
        and parsed.hostname
        and not parsed.username
        and not parsed.password
        and parsed.port in (None, 443)
        and not parsed.query
        and not parsed.fragment,
        "Use a public HTTPS document URL without credentials, query or fragment",
    )
    require(
        all(ipaddress.ip_address(x[4][0]).is_global for x in socket.getaddrinfo(parsed.hostname, 443)),
        "Use a local file for private resources",
    )
    with urllib.request.build_opener(NoRedirect).open(url, timeout=12) as res:
        return res.read(MAX_BYTES + 1)


def load_document(loc):
    if loc["kind"] == "url":
        return extract(website(loc["path"]), loc["path"])
    if loc["kind"] in ("git", "github"):
        path = loc["file"]
        require(
            re.fullmatch(r"[a-zA-Z0-9_./ -]+", path)
            and not path.startswith("/")
            and ".." not in Path(path).parts,
            "Invalid repository path",
        )
        ref = loc["ref"]
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", ref), "Invalid Git revision")

        if loc["kind"] == "github":
            project = loc["path"]
            require(
                re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*", project),
                "Invalid repository",
            )
            revision = urllib.parse.quote(ref, safe="")
            commit = json.loads(website(f"https://api.github.com/repos/{project}/commits/{revision}"))["sha"]
            require(re.fullmatch(r"[a-f0-9]{40}", commit), "Invalid commit from GitHub")
            loc["commit"] = commit
            url = f"https://raw.githubusercontent.com/{project}/{commit}/" + urllib.parse.quote(path)
            return extract(website(url), path)

        def git(args):
            p = subprocess.run(
                ["git", "-C", loc["path"], *args], capture_output=True, timeout=10, check=False
            )
            require(p.returncode == 0, "Cannot read local repository document")
            return p.stdout

        rev = git(["rev-parse", "--verify", ref + "^{commit}"]).decode().strip()
        obj = rev + ":" + path
        require(int(git(["cat-file", "-s", obj])) <= MAX_BYTES, "Repository file too large")
        loc["commit"] = rev
        return extract(git(["cat-file", "blob", obj]), path)
    p = Path(loc["path"])
    require(p.is_file() and p.stat().st_size <= MAX_BYTES, "Missing or oversized document")
    return extract(p.read_bytes(), p.name)


def source_path(t, src):
    return directory() / "policy" / name(t["name"]) / (name(src) + ".json")


def snapshot(loc):
    try:
        body = load_document(loc)
        require(body.strip(), "Empty policy document")
        return {
            "text": body,
            "digest": hashlib.sha256(body.encode()).hexdigest(),
            "location": loc,
            "fetched": int(time.time()),
            "failed": False,
        }
    except urllib.error.HTTPError as exc:
        raise Error(
            f"Policy request returned HTTP {exc.code}. Use the final public URL or import an authorized copy with --file."
        ) from exc
    except Exception as exc:
        raise Error(
            "Cannot read policy. Use a readable file, checked-out Git document, or direct public HTTPS URL. PDF requires pdftotext."
        ) from exc


def choose(t, selection, limits):
    from .config import settings

    with lock():
        conf = settings()
        require(conf["targets"].get(t["name"]) == t, "Settings changed, reload first")
        require(
            not t["sources"] or selection == "review",
            "Reviewed rules cannot be waived by selecting a generic profile",
        )
        if limits:
            t["limits"] = merge(t["limits"], json.loads(limits.read_text()))
        t["selection"] = selection
        conf["targets"][t["name"]] = t
        write(directory() / "targets.json", conf)
    return effective(t)


def change_source(t, a):
    src = name(a.source)
    path = source_path(t, src)
    with lock():
        from .config import settings

        conf = settings()
        require(conf["targets"].get(t["name"]) == t, "Settings changed, reload first")
        item = read(path, {})
        if a.operation == "add":
            require(src not in t["sources"], "Source exists. Use refresh")
            require(a.file or a.url or a.repo, "Specify --file, --url or --repo with --file")
            if a.repo:
                require(not a.url, "Choose a repository or URL")
                repository = Path(a.repo)
                public = a.repo.removeprefix("https://github.com/").removesuffix(".git").rstrip("/")
                loc = {
                    "kind": "git" if repository.is_dir() else "github",
                    "path": str(repository.resolve()) if repository.is_dir() else public,
                    "file": a.file or "AGENTS.md",
                    "ref": a.ref,
                }
            elif a.url:
                require(not a.file, "Use one source at a time")
                loc = {"kind": "url", "path": a.url}
            else:
                loc = {"kind": "file", "path": str(Path(a.file).resolve())}
            item = snapshot(loc)
            t["sources"].append(src)
            t["selection"] = "review"
            write(path, item)
            conf["targets"][t["name"]] = t
            write(directory() / "targets.json", conf)
        else:
            require(item and src in t["sources"], "Unknown policy source")
            if a.operation == "refresh":
                try:
                    item.update(snapshot(item["location"]))
                except Error:
                    item["failed"] = True
                    write(path, item)
                    raise
                write(path, item)
            if a.operation == "approve":
                require(
                    not item.get("failed") and a.digest == item["digest"],
                    "Review the current digest before approving",
                )
                rules = validate_rules(json.loads(Path(a.rules).read_text()))
                require(a.reference.strip() and len(a.reference) <= 256, "Give a section or page reference")
                if "approved" in item:
                    item["previous"] = item["approved"]["digest"]
                item["approved"] = {
                    "digest": item["digest"],
                    "rules": rules,
                    "reference": a.reference,
                    "text": item["text"],
                }
                write(path, item)
        if a.operation == "diff":
            before = item.get("approved", {}).get("text", "")
            return {
                "diff": "\n".join(
                    difflib.unified_diff(before.splitlines(), item["text"].splitlines(), lineterm="")
                ),
                "digest": item["digest"],
            }
        if a.operation == "read":
            return {
                "untrusted_document": item["text"],
                "digest": item["digest"],
                "location": item["location"],
            }
        return {
            "source": src,
            "digest": item["digest"],
            "reviewed": item.get("approved", {}).get("digest") == item["digest"],
        }
