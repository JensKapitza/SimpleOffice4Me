"""Private acceptance fixture using a staged key through an actual TLS handshake."""
import hashlib
from pathlib import Path
import tempfile
import unittest

from button_pairing import MasterPairing, Station
from station_identity_preview import prepare_station, _openssl
from test_peer_tls_delivery import EndpointFixtures, Link, LoopbackRelay
from contextlib import ExitStack
from subprocess import PIPE


def peer_key_fingerprint(tls):
    der = tls.getpeercert(binary_form=True)
    public = _openssl("x509", "-inform", "DER", "-pubkey", "-noout",
                      input=der, stdout=PIPE).stdout
    canonical = _openssl("pkey", "-pubin", "-outform", "DER",
                         input=public, stdout=PIPE).stdout
    return hashlib.sha256(canonical).hexdigest()


class CommissioningTest(unittest.TestCase):
    def test_only_the_key_staged_for_this_station_completes_pairing(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            endpoints = EndpointFixtures(root)
            pins = []
            for serial, label in enumerate(("a", "b"), 20):
                media = root / label
                media.mkdir()
                pins.append(prepare_station(media, "entrance"))
                key = media / "entrance" / "station.key"
                csr = media / "device.csr"
                cert = media / "device.pem"
                _openssl("req", "-new", "-key", str(key),
                         "-subj", "/CN=entrance", "-out", str(csr))
                _openssl("x509", "-req", "-in", str(csr), "-CA", str(endpoints.ca),
                         "-CAkey", str(root / "ca.key"), "-set_serial", str(serial),
                         "-days", "1", "-out", str(cert))
                endpoints.pairs[label] = cert, key

            self.assertNotEqual(*pins)
            slot = Station("Entrance", "ground", "ring-button")
            master = MasterPairing(root / "pairing.db", {pins[0]: slot})
            master.connect_edge(True)
            for label, pin, expected in (("b", pins[1], None), ("a", pins[0], slot)):
                with self.subTest(label=label), ExitStack() as stack:
                    relay = LoopbackRelay(stack)
                    link = Link(endpoints, label, "floor", "existing station", transit=relay)
                    self.assertTrue(endpoints.authenticates(link.client, "floor"))
                    self.assertEqual(b"PAIR1\n", link.send(0, b"PAIR1\n"))
                    observed = peer_key_fingerprint(link.server)
                    self.assertEqual(pin, observed)
                    self.assertEqual(expected, master.accept(observed))
