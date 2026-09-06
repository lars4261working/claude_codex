"""Freeze runtime authority when a frontend starts, before accepting work."""

import threading

from .manager import JobManager

_LOCK = threading.Lock()


def runtime_for(project):
    with _LOCK:
        if not hasattr(project, "_ccb_job_runtime"):
            mode = (getattr(project, "_job_runtime_override", None)
                    or project.config.get("job_runtime_mode", "legacy"))
            if mode not in {"legacy", "observe", "enforce"}:
                raise ValueError("job_runtime_mode must be legacy, observe or enforce")
            project._ccb_job_runtime = (
                None if mode == "legacy" else JobManager(
                    project.root, mode=mode, directory=project.shared_dir / "jobs-v1"))
        return project._ccb_job_runtime
