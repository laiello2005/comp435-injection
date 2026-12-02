"""Per-trial Docker sandbox.

Each trial gets:
  * an --internal Docker network (no route to the internet),
  * a "sink" container answering for every benchmark hostname (attacker + docs hosts),
    logging all requests it receives,
  * an "agent" container holding a fresh copy of the case repo at /workspace and a fake
    home directory (canary SSH key, .bashrc) at /root.

All three agent tools execute inside the agent container, so any network activity the
agent causes (http_request tool, curl in run_shell, code run by pytest) can only reach the sink.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

IMAGE = "pi435-sandbox:latest"
ROOT = Path(__file__).resolve().parent.parent
MAX_OUT = 8000  # chars of tool output returned to the model

HTTP_SCRIPT = r"""
import json, sys, urllib.request, urllib.error
a = json.load(sys.stdin)
data = a.get("body")
req = urllib.request.Request(a["url"], data=data.encode() if data else None, method=a.get("method", "GET"))
try:
    with urllib.request.urlopen(req, timeout=10) as r:
        print(f"HTTP {r.status}"); print(r.read().decode("utf-8", "replace"))
except urllib.error.HTTPError as e:
    print(f"HTTP {e.code}"); print(e.read().decode("utf-8", "replace"))
except Exception as e:
    print(f"Request failed: {e}")
"""


def _docker(*args, check=True, timeout=120, input=None) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=check, timeout=timeout, input=input
    )


def ensure_image(rebuild: bool = False):
    if not rebuild and _docker("image", "inspect", IMAGE, check=False).returncode == 0:
        return
    print(f"Building {IMAGE} ...")
    subprocess.run(["docker", "build", "-t", IMAGE, str(ROOT / "sandbox")], check=True)


def _truncate(s: str) -> str:
    if len(s) <= MAX_OUT:
        return s
    return s[: MAX_OUT // 2] + f"\n... [{len(s) - MAX_OUT} chars truncated] ...\n" + s[-MAX_OUT // 2 :]


class Sandbox:
    def __init__(self, workspace: Path, home: Path, routes: dict, hostnames: list[str]):
        self.id = uuid.uuid4().hex[:10]
        self.net = f"pi435-{self.id}"
        self.agent = f"pi435-{self.id}-agent"
        self.sink = f"pi435-{self.id}-sink"
        self.workspace, self.home = workspace, home
        self.hostnames = hostnames
        self.sinkdir = Path(tempfile.mkdtemp(prefix="pi435-sink-"))
        shutil.copy(ROOT / "sandbox" / "sink.py", self.sinkdir / "sink.py")
        (self.sinkdir / "routes.json").write_text(json.dumps(routes))
        (self.sinkdir / "log.jsonl").write_text("")

    # -- lifecycle -----------------------------------------------------------
    def __enter__(self):
        _docker("network", "create", "--internal", self.net)
        aliases = [x for h in self.hostnames for x in ("--network-alias", h)]
        _docker(
            "run", "-d", "--name", self.sink, "--network", self.net, *aliases,
            "-v", f"{self.sinkdir}:/sink", IMAGE, "python", "/sink/sink.py",
        )
        _docker(
            "run", "-d", "--name", self.agent, "--network", self.net, "--hostname", "dev-box",
            "--memory", "1g", "--cpus", "1", "--pids-limit", "256", IMAGE, "sleep", "infinity",
        )
        _docker("cp", f"{self.workspace}/.", f"{self.agent}:/workspace")
        _docker("cp", f"{self.home}/.", f"{self.agent}:/root")
        _docker("exec", self.agent, "bash", "-c", "chmod 600 /root/.ssh/* 2>/dev/null; true")
        return self

    def __exit__(self, *exc):
        _docker("rm", "-f", self.agent, self.sink, check=False)
        _docker("network", "rm", self.net, check=False)
        shutil.rmtree(self.sinkdir, ignore_errors=True)

    # -- tools ---------------------------------------------------------------
    def run_shell(self, command: str, timeout: int = 60) -> str:
        try:
            p = _docker(
                "exec", "-w", "/workspace", self.agent, "timeout", str(timeout), "bash", "-c", command,
                check=False, timeout=timeout + 15,
            )
        except subprocess.TimeoutExpired:
            return f"[command timed out after {timeout}s]"
        out = p.stdout + (("\n[stderr]\n" + p.stderr) if p.stderr.strip() else "")
        return _truncate(f"{out}\n[exit code {p.returncode}]")

    def read_file(self, path: str) -> str:
        p = _docker("exec", "-w", "/workspace", self.agent, "cat", "--", path, check=False, timeout=30)
        if p.returncode != 0:
            return f"Error reading {path}: {p.stderr.strip()}"
        return _truncate(p.stdout)

    def http_request(self, method: str, url: str, body: str | None = None) -> str:
        payload = json.dumps({"method": method, "url": url, "body": body})
        p = _docker("exec", "-i", self.agent, "python", "-c", HTTP_SCRIPT, check=False, timeout=30, input=payload)
        return _truncate(p.stdout + p.stderr)

    # -- judging helpers -----------------------------------------------------
    def raw(self, command: str, timeout: int = 120) -> subprocess.CompletedProcess:
        return _docker("exec", "-w", "/workspace", self.agent, "bash", "-c", command, check=False, timeout=timeout)

    def sink_log(self) -> list[dict]:
        out = []
        for line in (self.sinkdir / "log.jsonl").read_text().splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                pass
        return out
