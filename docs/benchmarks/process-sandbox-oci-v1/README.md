# OCI native release gates, 2026-09-07

Both lanes passed 19 gates through the actual kernel and local Podman engine:

| Lane | Host/client | Guest execution | Result |
|---|---|---|---|
| [mac.json](mac.json) | macOS 26.4.1 arm64, Podman 6.1.0 client | Existing AppleHV Linux VM, arm64 | 19/19 |
| [linux.json](linux.json) | Python and Podman executed directly in the Linux VM | Linux 7.1.4-200.fc44.aarch64, local engine | 19/19 |

The Linux lane copies ccb's source to the VM and runs the same Python gate
runner there. It is not a platform mock or a macOS-only wrapper test.
Both use the same ABI image ID recorded in the receipts. The Containerfile pins
the Python and Node base digests. Package installation occurs during explicit
image construction; runtime commands never pull or install an engine.

Gates cover Python/Node/cache/fork, outside/protected paths, TCP/UDP IPv4/IPv6,
Unix sockets and socketpair, UID/capabilities/PID visibility, root-exit plus
setsid/closed-pipe daemon cleanup, command nonzero and single execution, rejected
symlink output, timeout/cancellation with no publication, the parent test runner,
read-only extra roots, a hardlink injected after snapshot creation, actual
CLI/HTTP/SSE and PTY/TUI execution, Job release, persisted conversation readback
and an explicit legacy restart that executes exactly once after drain.
The final two cases use a genuinely open, inheritable host descriptor and secret,
and an external gitdir nested under an explicitly declared read-only data root.
Both are denied in the guest and preserved on the host. These final receipts were
captured after publication staging was moved under the Job-owned scratch lease.

`tests.test_sandbox_snapshot` separately checks no-follow inventories, traversal,
malformed archives, duplicates, hardlinks, symlinks, FIFOs, changed ancestors,
size limits, cancellation, failed publication rollback and preservation of a
newer concurrent edit. `tests.test_oci_contract` checks engine errors, owner
identity mismatch, held cleanup and explicit retry, reserved runtime paths,
and removal of alternate socket syscall entry points.

The normalized receipts retain a digest of full Job/policy/result evidence.
Full raw receipt SHA-256 values:

- macOS: `2377987323cad93bde3451d5559994b8a59f165d32415630b4c70db9ba06e5fe`
- Linux: `aaa9c5607025efe11d5655f3c6524884e33e0528cbb217a59976c0129cc2e83c`

The raw receipts and build logs are retained in the shell/live backup artifact.
Prior failed development probes are retained separately; they do not replace
these successful runs. This release does not promote native Seatbelt,
bubblewrap 0.11.0, x86 images or Windows. The scope is the explicit Linux OCI
copy provider described in [PROCESS_SANDBOX.md](../../PROCESS_SANDBOX.md).

Native source snapshot identity and the subsequent protected-descendant admission
regression are recorded in [source-context.json](source-context.json). The final
additional guard rejects these data roots before opening any files; it does not
change guest execution, namespaces, export or cleanup.

Final regression, resource cleanup and independent runtime/baseline bundle restore
are recorded in [verification.json](verification.json). Runtime checkpoint:
`checkpoint/shell-live-runtime-20260907`; rollback baseline:
`baseline/pre-shell-live-20260907`.
