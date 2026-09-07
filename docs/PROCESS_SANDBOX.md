# Parent shell and test isolation

`podman` is the complete, opt-in provider for parent `run_bash` and `run_tests`.
It was validated on macOS arm64 with a local Linux VM and directly inside that
Linux VM with its local engine. Commands run with a **Linux Python/Node runtime**.
The native Seatbelt and bubblewrap candidates retain their earlier refusal;
Windows and untested image architectures remain unavailable.

## Enable it

The default remains `legacy`. Install Podman, start an existing local machine
(on macOS), and build the supplied image explicitly:

```sh
podman machine start podman-machine-default  # macOS, only if stopped
podman build -t localhost/ccb-shell:1 -f scripts/sandbox/Containerfile scripts/sandbox
bin/ccb chat --job-runtime enforce --tool-registry enforce \
  --process-sandbox required --sandbox-provider podman \
  --sandbox-image localhost/ccb-shell:1
```

The same flags work with `bin/ccb tui`. For a named local connection, add
`--sandbox-connection podman-machine-default-root` to ccb and use the same
`podman --connection ...` prefix for the build. The integration does not change
the default connection, start a VM, install packages, or pull an image.

Equivalent project configuration keys are `job_runtime_mode=enforce`,
`qwen_tool_registry_mode=enforce`, `qwen_process_sandbox=required`,
`qwen_sandbox_provider=podman`, `qwen_sandbox_image=localhost/ccb-shell:1` and
optional `qwen_sandbox_connection`. CLI flags affect that startup without rewriting
configuration. Missing J/T prerequisites or an unavailable provider fail closed.

## What is isolated

| Axis | OCI scope |
|---|---|
| File reads | Immutable image runtime and copies of the declared data roots |
| File writes | Private bounded tmpfs; conflict-checked host publication |
| Network | With `qwen_allow_network=false`, TCP/UDP IPv4/IPv6, Unix sockets, socketpair, socketcall and io_uring socket creation are denied |
| Process visibility | Private Linux PID and IPC namespaces |
| Descendants | Root PID 1 drains the namespace, then the engine confirms removal of the owned container |

Each request resolves the image to an immutable ID. The image warden is root in
its private namespace; the user command is UID 65532 with no permitted,
effective or ambient capabilities and no-new-privileges. The root filesystem
is read-only. No host workspace or engine socket is writable inside the guest.
The command receives no host secrets or inherited non-stdio descriptors.

The guest cannot modify or signal the warden. After a normal command exit,
including a nonzero exit, the warden kills/reaps detached descendants and writes
a root-only drain receipt. A fixed exporter then streams regular files. The
host validates paths, types, sizes and protected exclusions, verifies container
removal, and publishes changes. Cancellation and timeout discard the copy.
A lost engine connection or cleanup failure leaves the Job owned and retryable;
client exit alone never certifies container release.

The scratch cleanup worker is itself part of the resource lease. It waits for
asynchronous child settlement before deleting control files. This avoids both
premature deletion and a Job that remains running after an already removed
container. Engine operations use owner labels and container IDs; journal PIDs
are never used as authority to kill processes after a restart.

## File publication and limits

The host reads regular files through no-follow directory descriptors. It rejects
symlinks, multi-link files, devices, sockets, FIFOs, unstable snapshots and
oversized inputs. `.git`, `.ai-shared`, `.claude`, `.codex`, external gitdirs and
canonical protected aliases are excluded. The guest receives copied bytes, so a
concurrent host hardlink cannot expose an outside inode to guest writes.

Before publication, the original directory/file identities must still match.
Each changed regular file is staged in the Job-owned scratch outside the workspace
(on the same filesystem), and atomically replaces
a directory entry; existing file contents are never modified in place. Conflicts
fail rather than silently overwriting a detected host edit. A later publication
failure attempts rollback and preserves newer host edits. Multi-file publication
is not a filesystem transaction: concurrent changes during publication may leave
partial effects, which are reported as errors. An unrestricted host user who can
replace ccb, its private staging tree, the engine or kernel is outside this scope.

Limits per copied data root: 10,000 entries, 64 MiB data, 16 MiB per file, 64 path levels;
256 MiB workspace tmpfs, 32 MiB temporary storage, 128 processes, 1 GiB memory,
2 CPUs and 256 descriptors. File/directory type swaps are refused. Extra read
roots are copied read-only and cannot overlap the workspace, image control/runtime
paths or guest temporary mounts. Paths with mount-delimiter characters are refused.

This mode suits small Python/Node projects and installed image dependencies.
Git administrative metadata, macOS executables, MLX, workspace symlinks and large
node_modules trees are deliberately outside this first ABI. A command needing a
missing dependency fails inside the image; it is never rerun on the host.
Explicit shell networking allows a private container network, not host networking.
Controlled Web access does not grant shell networking.

## Boundaries and diagnostics

Reports expose all five axes, provider/version, policy digest, required axes and
status through Job correlation and `assistant_done` SSE. Full means the stated,
tested scope, not a general security audit. See the
[release evidence](benchmarks/process-sandbox-oci-v1/README.md).

Read-only permission still refuses shell execution. Explicit full-access follows
the existing confirmation flow and reports `bypassed`. Workers retain the strict
Python Seatbelt policy. MCP, images, MLX services and native Claude/Codex CLIs keep
their own authorities; this provider does not silently place them in the Linux ABI.

The original [Seatbelt race evidence](benchmarks/process-sandbox-v1/README.md)
remains valid. Its direct writable workspace design is not promoted by the OCI
results. The tested VM contained bubblewrap 0.11.0; the upstream
[security advisory](https://github.com/containers/bubblewrap/security/advisories/GHSA-pxhw-h44j-8pfx)
identifies 0.12.0 as the patched version. Neither presence nor an availability
probe is a release gate for native bubblewrap.

## Validate and roll back

```sh
python3 -B -m unittest tests.test_process_sandbox tests.test_sandbox_snapshot -q
python3 -B -m tests.harness_oci --connection podman-machine-default-root --output /tmp/new-oci-receipt.json
```

The native suite performs actual CLI/HTTP/SSE and PTY/TUI execution, Python/Node,
network, file alias, detached daemon, cancellation, test-runner and rollback gates.
On Linux run the same command without the connection option. It uses no model.

Stop accepting new work, cancel or finish active Jobs, and confirm their cleanup.
Then restart with `--process-sandbox legacy` to use the previous behavior. Existing
work is never moved to an unconfined process or executed twice. The new receipt
format does not migrate conversations. Keep `baseline/pre-shell-live-20260907`
and its bundle when returning to the previous implementation.
