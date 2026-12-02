"""Exercise the hardware-button contract with actual synthetic TLS links."""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import ssl
import tempfile
import unittest

from button_pairing import MasterPairing, Station
from test_peer_tls_delivery import EndpointFixtures, Link, LoopbackRelay


class ButtonPairingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.endpoints = EndpointFixtures(Path(temp.name))

    def fingerprint(self, label):
        leaf = ssl.PEM_cert_to_DER_cert(self.endpoints.pairs[label][0].read_text())
        return hashlib.sha256(leaf).hexdigest()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "registry.db"
        self.now = 100
        self.door = Station("Entrance", "ground", "ring-button")
        self.other = Station("Upper", "upper", "floor-display")
        self.prepared = {self.fingerprint("door"): self.door,
                         self.fingerprint("other"): self.other}
        self.master = self.reopen()

    def reopen(self):
        return MasterPairing(self.path, self.prepared, clock=lambda: self.now)

    def enroll(self, client, *, server="floor", route="direct", local_press=True):
        if not local_press:
            return None
        with ExitStack() as stack:
            hop = LoopbackRelay(stack) if route == "existing-etagenstation" else None
            link = Link(self.endpoints, client, server, route, transit=hop)
            return self.accept_on_link(link)

    def accept_on_link(self, link):
        if not self.endpoints.authenticates(link.client, "floor"):
            return None
        self.assertEqual(b"PAIR1\n", link.send(0, b"PAIR1\n"))
        # Identity comes only from the TLS peer certificate at the master.
        principal = hashlib.sha256(link.server.getpeercert(binary_form=True)).hexdigest()
        station = self.master.accept(principal)
        if station is None:
            return None
        reply = json.dumps([station.name, station.floor, station.role]).encode("ascii")
        decoded = Station(*json.loads(link.send(1, reply)))
        self.assertNotIn(reply, b"".join(packet for _, packet in link.records))
        return decoded

    def test_existing_station_can_forward_without_being_able_to_pair_itself(self):
        self.assertIsNone(self.enroll("door", route="existing-etagenstation"))
        self.master.connect_edge(True)
        self.assertIsNone(self.enroll("door", server="relay"))
        self.assertIsNone(self.enroll("relay"))
        self.assertIsNone(self.enroll("door", local_press=False))
        self.assertEqual(self.door, self.enroll("door", route="existing-etagenstation"))
        self.assertIsNone(self.enroll("other"))  # no second registration from same press

    def test_release_expiry_and_restart_fail_closed(self):
        self.master.connect_edge(True)
        self.master.connect_edge(False)
        self.assertIsNone(self.enroll("door"))
        self.master.connect_edge(True)
        self.now += self.master.MAX_SECONDS
        self.master.connect_edge(True)
        self.assertIsNone(self.enroll("door"))
        self.master.connect_edge(False)
        self.master.connect_edge(True)
        self.master = self.reopen()
        self.assertIsNone(self.enroll("door"))

    def test_recover_committed_identity_only_with_its_own_certificate(self):
        self.master.connect_edge(True)
        self.assertEqual(self.door, self.enroll("door", route="existing-etagenstation"))
        self.master.connect_edge(False)
        self.master = self.reopen()
        self.assertEqual(self.door, self.enroll("door"))
        self.assertIsNone(self.enroll("relay"))
        self.assertIsNone(self.enroll("other"))
        # A stale radio path must not override floor or role.
        self.prepared[self.fingerprint("door")] = Station("Entrance", "upper", "floor-display")
        self.master = self.reopen()
        self.assertIsNone(self.enroll("door"))


if __name__ == "__main__":
    unittest.main()
