import unittest
from copy import deepcopy
from unittest.mock import Mock

from app.fritz_lamp_contract import switch_actuator


UID = "00001 0000001-1"
PATH = "/api/v0/smarthome/overview/units/00001%200000001-1"
BULB = {
    "UID": UID,
    "unitType": "dimmableColorBulb",
    "isGroupUnit": False,
    "isConnected": True,
    "interfaces": {
        "onOffInterface": {"active": False, "state": "valid", "isLockedDeviceApi": False}
    },
}


class TestLampContract(unittest.TestCase):
    def call_switch(self, active=True, *, unit=BULB, gate=None, uid=UID):
        read = Mock(return_value=unit)
        write = Mock()
        if gate is None:
            gate = Mock(return_value=True)
        result = switch_actuator(uid, active, read=read, write=write, may_dispatch=gate)
        return result, read, write

    def test_only_explicit_on_off_is_sent(self):
        for active in (True, False):
            with self.subTest(active=active):
                status, read, write = self.call_switch(active)
                self.assertEqual(status, "accepted")
                read.assert_called_once_with(PATH)
                write.assert_called_once_with(
                    PATH, {"interfaces": {"onOffInterface": {"active": active}}}
                )

    def test_zigbee_switch_unit_accepts_on_and_off(self):
        uid = "Z0017880108AFB58C0B"
        unit = dict(BULB, UID=uid, unitType="avmPlugSocket")
        for active in (True, False):
            with self.subTest(active=active):
                status, read, write = self.call_switch(active, unit=unit, uid=uid)
                self.assertEqual(status, "accepted")
                endpoint = "/api/v0/smarthome/overview/units/" + uid
                read.assert_called_once_with(endpoint)
                write.assert_called_once_with(endpoint, {"interfaces": {"onOffInterface": {"active": active}}})

    def test_not_permitted_or_expired_before_get_has_no_io(self):
        status, read, write = self.call_switch(gate=Mock(return_value=False))
        self.assertEqual(status, "not_dispatched")
        read.assert_not_called()
        write.assert_not_called()

    def test_permission_or_deadline_changes_during_get(self):
        status, read, write = self.call_switch(gate=Mock(side_effect=[True, False]))
        self.assertEqual(status, "not_dispatched")
        read.assert_called_once_with(PATH)
        write.assert_not_called()

    def test_only_approved_connected_unlocked_switches(self):
        cases = [
            None,
            {"errors": []},
            dict(BULB, UID="00002-1"),
            dict(BULB, isConnected="true"),
            dict(BULB, isGroupUnit=True),
            dict(BULB, unitType="motionSensor", interfaces={"alertInterface": {"state": "valid"}}),
            dict(BULB, interfaces={"onOffInterface": {"active": False, "state": "invalid", "isLockedDeviceApi": False}}),
            dict(BULB, interfaces={"onOffInterface": {"active": True}}),
        ]
        locked = deepcopy(BULB)
        locked["interfaces"]["onOffInterface"]["isLockedDeviceApi"] = True
        for unit in cases + [locked]:
            with self.subTest(unit=unit):
                status, _, write = self.call_switch(unit=unit)
                self.assertEqual(status, "lamp_unavailable")
                write.assert_not_called()

    def test_invalid_inputs_do_not_touch_transport(self):
        for bad_uid, active in [("../extra", True), ("", True), (UID, "on"), (UID, 1)]:
            with self.subTest(uid=bad_uid, active=active):
                read, write, gate = Mock(), Mock(), Mock()
                with self.assertRaises(ValueError):
                    switch_actuator(bad_uid, active, read=read, write=write, may_dispatch=gate)
                read.assert_not_called()
                write.assert_not_called()
                gate.assert_not_called()

    def test_write_response_lost_is_never_resent(self):
        write = Mock(side_effect=TimeoutError)
        with self.assertRaises(TimeoutError):
            switch_actuator(UID, True, read=Mock(return_value=BULB), write=write,
                        may_dispatch=lambda: True)
        write.assert_called_once()


if __name__ == "__main__":
    unittest.main()
