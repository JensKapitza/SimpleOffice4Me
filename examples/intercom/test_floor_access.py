import unittest
from dataclasses import replace

from floor_access import ButtonBinding, PHOTO_SECONDS, Scope, Viewer, archive_visible, create_ring, live_view


class FloorAccessTest(unittest.TestCase):
    def setUp(self):
        floor1 = Scope("home", "floor-1")
        floor2 = Scope("home", "floor-2")
        self.a = Viewer(floor1, True, True)
        self.b = Viewer(floor2, True, True)
        self.admin = Viewer(floor1, True, True, configuration_admin=True)
        self.other_site = Viewer(Scope("other", "floor-1"), True, True)
        self.bind_a = ButtonBinding("door", floor1, ("hall", "entrance"), "entrance", 4)
        self.bind_b = ButtonBinding("door", floor2, ("entrance", "side"), "side", 4)
        self.ring_a = create_ring(self.bind_a, "door", "server-a", 100)
        self.ring_b = create_ring(self.bind_b, "door", "server-b", 101)

    def test_device_grant_has_fixed_scope(self):
        self.assertIsNone(create_ring(self.bind_a, "door-other", "server-a", 100))
        self.assertIsNone(create_ring(replace(self.bind_a, enabled=False), "door", "server-a", 100))
        self.assertEqual(self.ring_a.button.scope, self.a.scope)

    def test_a_camera_less_ring_has_no_live_or_archive_grant(self):
        binding = replace(self.bind_a, cameras=(), entrance="")
        ring = create_ring(binding, "door", "server-a", 100)
        self.assertIsNotNone(ring)
        self.assertEqual((), live_view(self.a, ring, binding, 100))
        self.assertFalse(archive_visible(self.a, ring, "", 100,
                                         archive_granted_on_capture=True, archive_granted_now=True))

    def test_shared_camera_does_not_share_ring(self):
        self.assertEqual(("entrance", "hall"), live_view(self.a, self.ring_a, self.bind_a, 100))
        self.assertEqual(("side", "entrance"), live_view(self.b, self.ring_b, self.bind_b, 101))
        self.assertEqual((), live_view(self.b, self.ring_a, self.bind_a, 102, "entrance"))
        self.assertEqual((), live_view(self.a, self.ring_b, self.bind_b, 102, "entrance"))
        self.assertEqual((), live_view(self.a, self.ring_a, self.bind_a, 102, "side"))
        self.assertEqual((), live_view(self.other_site, self.ring_a, self.bind_a, 102))

    def test_limits_and_revocation_are_exact(self):
        for now in (99, 400, 401):
            self.assertEqual((), live_view(self.a, self.ring_a, self.bind_a, now))
        self.assertEqual(("entrance",), live_view(self.a, self.ring_a, self.bind_a, 399, "entrance"))
        self.assertEqual((), live_view(self.a, self.ring_a, replace(self.bind_a, revision=5), 300))
        self.assertEqual((), live_view(self.a, self.ring_a, replace(self.bind_a, enabled=False), 300))

    def test_admin_role_is_not_content_access(self):
        self.assertEqual((), live_view(self.admin, self.ring_a, self.bind_a, 100))
        self.assertFalse(archive_visible(self.admin, self.ring_a, "entrance", 100,
                                         archive_granted_on_capture=True, archive_granted_now=True))

    def test_archive_requires_floor_key_and_both_grants(self):
        def read(viewer, at, original=True, current=True, camera="entrance"):
            return archive_visible(viewer, self.ring_a, camera, at,
                                   archive_granted_on_capture=original, archive_granted_now=current)
        self.assertTrue(read(self.a, 100 + PHOTO_SECONDS - 1))
        self.assertFalse(read(self.a, 100 + PHOTO_SECONDS))
        self.assertFalse(read(self.a, 99))
        self.assertFalse(read(self.b, 101))
        self.assertFalse(read(self.other_site, 101))
        self.assertFalse(read(self.a, 101, original=False))
        self.assertFalse(read(self.a, 101, current=False))
        self.assertFalse(read(self.a, 101, camera="hall"))
        self.assertFalse(read(replace(self.a, floor_key_confirmed=False), 101))


if __name__ == "__main__":
    unittest.main()
