# Android SSH dependency acceptance

This separate test APK never changes or replaces the SimpleOffice APK. It has no
launcher, service, persistent settings, real accounts, or deployment signing keys.
The instrumentation only runs on a disposable Android emulator. It installs the
exact ARM64 CPython 3.14 wheels from this Actions run, imports them, and checks
bcrypt plus an authenticated Ed25519 SFTP read over a loopback-only connection.
Both key pairs are ephemeral. The client verifies the pinned test host key,
and the server makes one synthetic, read-only file available. No shell is started.

GitHub Actions runs the complete test. For a Linux-only control run, use matching
Paramiko, bcrypt and PyNaCl, then set PYTHONPATH to src/main/python and call
`ssh_wheel_smoke.verify_dependencies()`. That control does not validate Android
or produce a release artifact.
