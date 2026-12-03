"""Short-lived synthetic TLS fixtures for local intercom self-tests only."""
import hashlib
import ssl
import subprocess


def openssl(*command):
    subprocess.run(["openssl", *command], check=True, capture_output=True, timeout=15)


class EndpointFixtures:
    def __init__(self, path):
        ca_cert, ca_key = path / "ca.pem", path / "ca.key"
        openssl("req", "-new", "-x509", "-newkey", "ec",
                "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-days", "1",
                "-subj", "/CN=Intercom fixture only",
                "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                "-addext", "keyUsage=critical,keyCertSign,cRLSign",
                "-addext", "subjectKeyIdentifier=hash", "-out", ca_cert, "-keyout", ca_key)
        self.ca, self.pairs = ca_cert, {}
        for n, label in enumerate(("door", "floor", "relay", "other"), 1):
            cert, key, csr = (path / f"{label}.{ext}" for ext in ("pem", "key", "csr"))
            openssl("req", "-new", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                    "-subj", f"/CN={label}", "-keyout", key, "-out", csr)
            extensions = path / f"{label}.cnf"
            extensions.write_text(
                "basicConstraints=critical,CA:FALSE\n"
                "keyUsage=critical,digitalSignature\n"
                "extendedKeyUsage=serverAuth,clientAuth\n"
                "subjectKeyIdentifier=hash\n"
                "authorityKeyIdentifier=keyid:always\n"
                f"subjectAltName=DNS:{label}\n",
                encoding="ascii",
            )
            openssl("x509", "-req", "-in", csr, "-CA", ca_cert, "-CAkey", ca_key,
                    "-extfile", extensions,
                    "-set_serial", str(n), "-days", "1", "-out", cert)
            self.pairs[label] = cert, key

    def context(self, label, server):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
        if not server:
            # The exact certificate is pinned below, before any application I/O.
            ctx.check_hostname = False
        ctx.minimum_version = ssl.TLSVersion.TLSv1_3
        ctx.verify_flags |= ssl.VERIFY_X509_STRICT
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(cafile=self.ca)
        ctx.load_cert_chain(*self.pairs[label])
        return ctx

    def authenticates(self, peer, expected):
        cert = self.pairs[expected][0]
        fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text())).digest()
        return hashlib.sha256(peer.getpeercert(binary_form=True)).digest() == fingerprint
