"""Native policy builders. Unpassed release gates always remain explicit."""

from __future__ import annotations

import json
import os
import platform
import sys
import threading
from pathlib import Path
from typing import Protocol

from ...jobs.processes import ProcessRequest, run_process
from .contracts import (Axis, EnforcementReport, ErrorCode, SandboxError,
                        SandboxPlan, SandboxRequest, Strength, identity, policy_digest)

POLICY_VERSION = "1"
_CACHE, _CACHE_LOCK = {}, threading.Lock()
_START = "import os,sys,json;from pathlib import Path;Path(sys.argv[1]).write_text('started');a=json.loads(sys.argv[2]);os.execvpe(a[0],a,dict(os.environ))"


class SandboxProvider(Protocol):
    def plan(self, request: SandboxRequest) -> SandboxPlan: ...


def runtime_roots():
    # This initial candidate intentionally promises only known OS/Python roots.
    # Additional npm/Homebrew runtimes need their own native gate, not all of /.
    candidates = [Path(sys.prefix).resolve(), Path(sys.base_prefix).resolve()]
    if sys.platform == "darwin":
        candidates += [Path(p) for p in ("/System", "/bin", "/sbin", "/usr/bin",
            "/usr/lib", "/usr/libexec", "/usr/sbin", "/usr/share/locale", "/usr/share/zoneinfo")]
    else:
        candidates += [Path(p).resolve() for p in ("/bin", "/lib", "/lib64", "/usr/bin", "/usr/lib")]
    return tuple(dict.fromkeys(p.resolve(strict=True) for p in candidates if p.is_dir()))


def _identities(request, executable=None):
    paths = [request.workspace, request.scratch, *request.read_roots,
             *request.runtime_roots, *request.protected]
    if executable is not None:
        paths.append(executable)
    return tuple((str(path), identity(path)) for path in dict.fromkeys(paths) if path.exists())


def _axes(*, filesystem, network=Strength.UNAVAILABLE, process=Strength.PARTIAL,
          descendants=Strength.PARTIAL, gaps=()):
    return (
        Axis("fs_read", filesystem, "declared workspace/read/runtime roots", gaps),
        Axis("fs_write", filesystem, "workspace/scratch; protected roots excluded", gaps),
        Axis("network", network, "TCP/UDP IPv4/IPv6 and AF_UNIX; non-stdio inherited fds closed",
             () if network in {Strength.FULL, Strength.NOT_REQUESTED} else ("native socket release gate incomplete",)),
        Axis("process_visibility", process, "visibility outside the command's descendants",
             ("Seatbelt/PGID do not provide a PID namespace",) if process != Strength.FULL else ()),
        Axis("descendant_cleanup", descendants, "including setsid/reparent and closed-pipe daemons",
             ("PGID supervisor cannot prove closed-pipe session escape cleanup",)
             if descendants != Strength.FULL else ()),
    )


def unconfined_report(*, bypassed=False):
    return EnforcementReport("none", POLICY_VERSION, "required" if bypassed else "legacy",
        _axes(filesystem=Strength.UNAVAILABLE, network=Strength.NOT_REQUESTED),
        status="bypassed" if bypassed else "legacy",
        issues=("explicit full-access; no OS confinement" if bypassed
                else "legacy command/path rules are a soft boundary",))


def _trusted_executable(path):
    try:
        info = path.stat()
        return path.is_file() and info.st_uid == 0 and not info.st_mode & 0o022 and os.access(path, os.X_OK)
    except OSError:
        return False


def seatbelt_policy(request):
    def literal(path):
        return json.dumps(str(path), ensure_ascii=False)
    reads = (request.workspace, request.scratch, *request.read_roots, *request.runtime_roots)
    metadata = sorted({p for path in reads for p in (path, *path.parents)}, key=str)
    profile = ["(version 1)", "(deny default)", '(import "system.sb")',
               "(deny file-read*)", "(deny file-write*)", "(allow process*)",
               "(allow file-read-metadata " + " ".join(f"(literal {literal(p)})" for p in metadata) + ")",
               "(allow file-read* " + " ".join(f"(subpath {literal(p)})" for p in reads) + ")",
               f'(allow file-write* (literal "/dev/null") (subpath {literal(request.workspace)}) (subpath {literal(request.scratch)}))',
               # Blocking the sandbox's own link() does not stop a concurrent
               # external same-UID process injecting a hardlink. Report partial.
               "(deny file-link)"]
    for path in request.protected:
        profile.append(f"(deny file-write* (literal {literal(path)}) (subpath {literal(path)}))")
    profile.append("(allow network*)" if request.allow_network else "(deny network*)")
    return "\n".join(profile) + "\n"


class SeatbeltProvider:
    executable = Path("/usr/bin/sandbox-exec")

    def probe(self):
        if sys.platform != "darwin" or not _trusted_executable(self.executable):
            return {"available": False, "reason": "trusted sandbox-exec unavailable"}
        key = (platform.release(), platform.machine(), POLICY_VERSION,
               identity(self.executable), identity(Path(sys.executable).resolve()))
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
        if cached is not None:
            return dict(cached)
        try:
            result = run_process(ProcessRequest((str(self.executable), "-p",
                "(version 1)(deny default)(allow process-exec)(allow file-read*)", "/usr/bin/true"),
                Path("/"), env={"PATH": "/usr/bin:/bin"}, timeout=2,
                producer="sandbox-probe", output_bytes=1024))
            available = result.returncode == 0 and result.cleanup.released
            value = {"available": available, "reason": "native exec smoke only; not release certification"}
        except OSError:
            value = {"available": False, "reason": "native sandbox probe could not start"}
        with _CACHE_LOCK:
            _CACHE[key] = dict(value)
        return value

    def plan(self, request):
        probe = self.probe()
        available = probe["available"]
        profile = seatbelt_policy(request)
        report = EnforcementReport("seatbelt", platform.release() + "/" + POLICY_VERSION,
            "required", _axes(filesystem=Strength.PARTIAL if available else Strength.UNAVAILABLE,
                network=Strength.NOT_REQUESTED if request.allow_network else Strength.UNAVAILABLE,
                gaps=("same-UID workspace hardlink/rename race is not confined",)),
            request.required, policy_digest({"profile": profile, "environment_keys": [k for k, _ in request.environment]}),
            status="policy-partial" if available else "policy-unavailable",
            issues=("direct-workspace alias race reproduced on macOS; required admission remains closed",
                    "generic npm and complete network gates not yet passed", probe["reason"]))
        marker = request.scratch / "sandbox-started"
        argv = (str(self.executable), "-p", profile, str(Path(sys.executable).resolve()),
                "-I", "-c", _START, str(marker), json.dumps(request.argv))
        return SandboxPlan(request, argv, report, _identities(request, self.executable), marker)


def bubblewrap_argv(request, executable=Path("/usr/bin/bwrap")):
    """An isolated root; never expose host / with a single read-only bind."""
    argv = [str(executable), "--die-with-parent", "--new-session", "--unshare-user",
            "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--proc", "/proc", "--dev", "/dev"]
    if not request.allow_network:
        argv.append("--unshare-net")
    for path in dict.fromkeys((*request.runtime_roots, *request.read_roots)):
        argv.extend(("--ro-bind", str(path), str(path)))
    argv.extend(("--bind", str(request.workspace), str(request.workspace),
                 "--bind", str(request.scratch), str(request.scratch)))
    for path in request.protected:
        if path.exists():
            argv.extend(("--ro-bind", str(path), str(path)))
    argv.extend(("--chdir", str(request.workspace), "--", *request.argv))
    return tuple(argv)


class BubblewrapProvider:
    executable = Path("/usr/bin/bwrap")

    def probe(self):
        if sys.platform != "linux" or not _trusted_executable(self.executable):
            return {"available": False, "reason": "trusted bwrap unavailable on this host"}
        try:
            # Actual namespaces must work; binary presence is not sufficient.
            result = run_process(ProcessRequest((str(self.executable), "--unshare-all",
                "--new-session", "--die-with-parent", "--ro-bind", "/usr", "/usr",
                "--proc", "/proc", "--dev", "/dev", "--", "/usr/bin/true"),
                Path("/"), env={"PATH": "/usr/bin:/bin"}, timeout=2,
                producer="sandbox-probe", output_bytes=1024))
            available = result.returncode == 0 and result.cleanup.released
            return {"available": available, "reason": "namespace smoke; native release suite still required"}
        except OSError:
            return {"available": False, "reason": "namespace probe could not start"}

    def plan(self, request):
        probe = self.probe()
        argv = bubblewrap_argv(request, self.executable)
        report = EnforcementReport("bubblewrap-experimental", POLICY_VERSION, "required",
            _axes(filesystem=Strength.UNAVAILABLE, process=Strength.UNAVAILABLE,
                  descendants=Strength.UNAVAILABLE), request.required,
            policy_digest({"argv": argv, "environment_keys": [k for k, _ in request.environment]}),
            status="policy-unavailable", issues=(probe["reason"],
                "native Linux file/socket/fd/process release gates have not been run"))
        return SandboxPlan(request, argv, report, _identities(request, self.executable))


class UnavailableProvider:
    def plan(self, request):
        report = EnforcementReport("unavailable", POLICY_VERSION, "required",
            _axes(filesystem=Strength.UNAVAILABLE, process=Strength.UNAVAILABLE,
                  descendants=Strength.UNAVAILABLE), request.required,
            policy_digest({"workspace": str(request.workspace), "required": request.required,
                           "platform": sys.platform, "policy_version": POLICY_VERSION}),
            status="policy-unavailable", issues=("Windows/Landlock/this platform has no validated provider",))
        return SandboxPlan(request, (), report, ())


def provider_for(platform_name=None):
    name = sys.platform if platform_name is None else platform_name
    return SeatbeltProvider() if name == "darwin" else BubblewrapProvider() if name == "linux" else UnavailableProvider()
