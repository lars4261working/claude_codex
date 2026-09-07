# Seccomp profile provenance

`seccomp.json` is the containers/common default profile distributed by Fedora
`containers-common-0.69.0-1.fc44.aarch64`, copied from
`/usr/share/containers/seccomp.json` on the native Linux gate machine.
The original file's SHA-256 is
`9b755202516aee4b45d9d411ab800c20fe4f7af97166a93b7f07d5b16c1a4ecd`.
The vendored copy changes JSON indentation only. Upstream:
https://github.com/containers/common (Apache-2.0; see `SECCOMP-LICENSE`).

The host creates a per-job derivative at runtime. With shell networking denied,
it removes `socket`, `socketpair`, the 32-bit `socketcall` multiplexor, and the
`io_uring_*` entry points from every allow rule. All other rules and the default
deny action remain intact. This prevents alternate socket-creation entry points
from silently broadening the stated network boundary.

Changes to this profile, its generator, the ABI image or execution architecture
require rerunning the native gates. The initial released architecture is arm64;
x86/Windows and the native Seatbelt/bubblewrap adapters are not promoted by the
arm64 OCI results.
