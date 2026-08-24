"""Shared fixed Git invocation policy for parent tools and worker isolation."""

from __future__ import annotations

import os
from collections.abc import Mapping


SAFE_GIT_PREFIX = (
    "git", "--no-pager", "--literal-pathspecs", "--no-optional-locks",
    "-c", "core.fsmonitor=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.attributesFile=/dev/null",
    "-c", "core.excludesFile=/dev/null",
    "-c", "diff.external=",
    "-c", "diff.trustExitCode=false",
    "-c", "status.renames=false",
    "-c", "core.quotePath=false",
)

def safe_git_env(source: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return an environment which cannot redirect Git outside the fixed cwd."""

    env = dict(os.environ if source is None else source)
    # Git has many authority-bearing and output-writing variables, including
    # open-ended GIT_CONFIG_KEY_n and GIT_TRACE2_* families.  An allowlist is
    # safer than trying to enumerate them: none is required by these read/apply
    # fixed-argv operations.
    for key in tuple(env):
        if key.startswith("GIT_"):
            env.pop(key, None)
    env.update({
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "LC_ALL": "C",
    })
    return env


__all__ = ["SAFE_GIT_PREFIX", "safe_git_env"]
