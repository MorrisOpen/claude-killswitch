import unittest

import helpers  # noqa: F401
from killswitch.mullvad import parse_status


class ParseStatusTest(unittest.TestCase):
    def test_connected(self):
        status = parse_status({
            "state": "connected",
            "details": {
                "location": {"hostname": "se-sto-wg-001", "ipv4": "1.2.3.4", "city": "Stockholm"},
                "endpoint": {"tunnel_interface": "wg0-mullvad"},
            },
        })
        self.assertEqual(status["state"], "connected")
        self.assertEqual(status["hostname"], "se-sto-wg-001")
        self.assertEqual(status["ipv4"], "1.2.3.4")
        self.assertEqual(status["tunnel_if"], "wg0-mullvad")

    def test_other_shapes(self):
        # "details" is a string while disconnecting, null when disconnected
        samples = [
            {"state": "disconnecting", "details": "reconnect"},
            {"state": "disconnected", "details": None},
            {"state": "connecting", "details": {"location": None, "endpoint": "x"}},
            {"state": "error", "details": {"cause": "is_offline"}},
            "disconnected",
            42,
        ]
        for sample in samples:
            with self.subTest(sample=sample):
                self.assertNotEqual(parse_status(sample)["state"], "connected")


if __name__ == "__main__":
    unittest.main()
