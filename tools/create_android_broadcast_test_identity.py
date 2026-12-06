"""Generate disposable identities for the Android instrumentation APK only."""
import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


def openssl(*command):
    subprocess.run(["openssl", *map(str, command)], check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=15)


def create(output: Path):
    # The output must be a new debug-test assets directory selected by CI.
    output.mkdir(parents=True, mode=0o700, exist_ok=False)
    with TemporaryDirectory(prefix="android-broadcast-test-") as work:
        root = Path(work)
        ca, secret = root / "ca.pem", root / "ca.key"
        openssl("req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                "-noenc", "-days", "1", "-subj", "/CN=Ephemeral Android broadcast acceptance",
                "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-out", ca, "-keyout", secret)
        (output / "authority.pem").write_bytes(ca.read_bytes())
        for serial, (name, role) in enumerate((("receiver", "serverAuth"), ("sender", "clientAuth")), 1):
            cert, key, csr = (root / f"{name}.{suffix}" for suffix in ("pem", "key", "csr"))
            ext = root / f"{name}.cnf"
            ext.write_text("basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                           f"extendedKeyUsage={role}\n"
                           + ("subjectAltName=DNS:localhost\n" if name == "receiver" else ""), encoding="ascii")
            openssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                    "-noenc", "-subj", f"/CN=ephemeral-{name}", "-out", csr, "-keyout", key)
            openssl("x509", "-req", "-in", csr, "-CA", ca, "-CAkey", secret,
                    "-extfile", ext, "-set_serial", serial, "-days", "1", "-out", cert)
            # Test assets only: keep the archive readable by the AVD's PKCS12 provider.
            # These synthetic credentials never authenticate in a user's pairing store.
            openssl("pkcs12", "-export", "-inkey", key, "-in", cert, "-certfile", ca, "-name", name,
                    "-keypbe", "PBE-SHA1-3DES", "-certpbe", "PBE-SHA1-3DES", "-macalg", "sha1",
                    "-passout", "pass:synthetic-fixture-only", "-out", output / f"{name}.p12")


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    args.add_argument("output", type=Path)
    create(args.parse_args().output)
