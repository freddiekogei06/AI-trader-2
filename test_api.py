"""Tests for the local-only MT5 dashboard API."""

import unittest

import api
from mt5_live import MT5GoldScanner


class TestLocalApi(unittest.TestCase):
    def setUp(self):
        self.previous_scanner = api.scanner
        api.scanner = MT5GoldScanner(environ={})
        api.app.config["TESTING"] = True
        self.client = api.app.test_client()

    def tearDown(self):
        api.scanner = self.previous_scanner
        api.app.config["TESTING"] = False

    def test_dashboard_and_analysis_are_served_locally(self):
        page = self.client.get("/")
        data = self.client.get("/analysis")

        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Connect Deriv MT5", page.data)
        self.assertEqual(data.status_code, 200)
        self.assertFalse(data.json["automatic_order_execution"])
        page.close()
        data.close()

    def test_cross_origin_credential_post_is_rejected(self):
        response = self.client.post(
            "/connect",
            json={
                "login": "123456",
                "password": "not-a-real-password",
                "server": "Deriv-Server",
            },
            headers={"Origin": "https://example.invalid"},
        )

        self.assertEqual(response.status_code, 403)

    def test_live_trading_cannot_arm_without_account_connection(self):
        response = self.client.post(
            "/trading",
            json={"enabled": True, "acknowledged": True},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("Connect to your Deriv MT5 account first", response.json["error"])

    def test_non_loopback_request_is_rejected(self):
        response = self.client.post(
            "/trading",
            json={"enabled": False},
            environ_base={"REMOTE_ADDR": "192.0.2.10"},
        )

        self.assertEqual(response.status_code, 403)

    def test_dns_rebinding_host_is_rejected(self):
        response = self.client.post(
            "/trading",
            json={"enabled": False},
            headers={
                "Host": "attacker.example",
                "Origin": "http://attacker.example",
            },
        )

        self.assertEqual(response.status_code, 403)


if __name__ == "__main__":
    unittest.main()
