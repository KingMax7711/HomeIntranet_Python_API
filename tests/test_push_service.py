import base64
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from requests import Response, Timeout

from generate_push_keys import generate
from models import PushSubscription
from push_service import InvalidSubscription, PushConfigurationError, PushService


def encode(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class WebPushTests(unittest.TestCase):
    def test_retry_after(self):
        from push_service import _retry_after
        from datetime import timedelta
        from email.utils import format_datetime
        later = datetime.now(timezone.utc) + timedelta(minutes=5)
        self.assertIn(_retry_after(format_datetime(later, usegmt=True)), range(295, 301))
        self.assertEqual(_retry_after("90"), 90)
        self.assertIsNone(_retry_after("invalid"))

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "fixture.json"
        generate(self.path)
        env = patch.dict(os.environ, WEB_PUSH_ENABLED="true", VAPID_SUBJECT="mailto:test@example.org",
                         WEB_PUSH_KEYS_FILE=str(self.path))
        env.start()
        self.addCleanup(env.stop)
        self.service = PushService.from_env()
        public = ec.generate_private_key(ec.SECP256R1()).public_key()
        self.info = {
            "endpoint": "https://fcm.googleapis.com/fcm/send/fixture",
            "keys": {"auth": encode(os.urandom(16)),
                     "p256dh": encode(public.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint))},
        }
        digest, encrypted = self.service.protect(7, self.info)
        self.device = PushSubscription(user_id=7, endpoint_hash=digest, subscription_encrypted=encrypted,
                                       enabled=True)

    def test_config(self):
        with self.assertRaises(FileExistsError):
            generate(self.path)
        self.assertEqual(self.service.public_key, PushService.from_env().public_key)
        self.assertEqual(len(self.service.public_key), 87)
        del os.environ["WEB_PUSH_ENABLED"]
        self.assertIsNone(PushService.from_env())
        os.environ["WEB_PUSH_ENABLED"] = "true"
        del os.environ["WEB_PUSH_KEYS_FILE"]
        with self.assertRaises(PushConfigurationError):
            PushService.from_env()

    def test_validation(self):
        for url in ["http://fcm.googleapis.com/x", "https://localhost/x", "https://fcm.googleapis.com:444/x",
                    "https://fcm.googleapis.com.example.org/x", "https://example.org@web.push.apple.com/x",
                    "https://web.push.apple.com/", "https://web.push.apple.com/x#bad"]:
            with self.assertRaises(InvalidSubscription):
                self.service.protect(7, {**self.info, "endpoint": url})
        for key in ["p256dh", "auth"]:
            with self.assertRaises(InvalidSubscription):
                self.service.protect(7, {**self.info, "keys": {**self.info["keys"], key: "invalid"}})

    @patch("requests.sessions.Session.send")
    def test_protected(self, send):
        digest, token = self.service.protect(7, self.info)
        self.assertEqual(digest, self.device.endpoint_hash)
        self.assertNotEqual(token, self.device.subscription_encrypted)
        self.assertNotIn(b"googleapis", token)
        self.assertEqual(self.service.send(self.device, user_id=8, ttl=20).status, "cancelled")
        self.device.user_id = 8
        self.assertEqual(self.service.send(self.device, user_id=8, ttl=20).status, "failed")
        self.device.user_id = 7
        self.device.subscription_encrypted = token[:-8]
        self.assertEqual(self.service.send(self.device, user_id=7, ttl=20).status, "failed")
        send.assert_not_called()

    @patch("requests.sessions.Session.send")
    def test_disabled_and_expired(self, send):
        self.device.enabled = False
        self.assertEqual(self.service.send(self.device, user_id=7, ttl=20).status, "cancelled")
        self.device.enabled = True
        self.device.expires_at = datetime.now(timezone.utc)
        self.assertEqual(self.service.send(self.device, user_id=7, ttl=20).status, "gone")
        send.assert_not_called()

    @patch("push_service.WebPusher.send")
    def test_preview_privacy_and_limits(self, send):
        import json
        send.return_value.status_code = 201
        for kind in (None, "fridge.expiry"):
            result = self.service.send(self.device, user_id=7, ttl=300, kind=kind,
                                       delivery_id=37, preview=("Frigo", "Lait\n" + "é" * 300))
            self.assertEqual(result.status, "accepted")
            data = json.loads(send.call_args.args[0])
            if not kind:
                self.assertEqual(data, {"type": "notification", "deliveryId": 37})
            else:
                self.assertEqual(data["title"], "Frigo")
                self.assertEqual(data["body"], "Lait " + "é" * 174 + "…")

    @patch("requests.sessions.Session.send")
    def test_transport(self, send):
        response = Response()
        response._content = b""
        response.headers["Retry-After"] = "120"
        send.return_value = response
        for status, expected in [(201, "accepted"), (302, "failed"), (403, "failed"), (404, "gone"),
                                 (410, "gone"), (429, "retry"), (503, "retry")]:
            response.status_code = status
            result = self.service.send(self.device, user_id=7, ttl=300)
            self.assertEqual(result.status, expected, result)
            if status == 429:
                self.assertEqual(result.retry_after, 120)
            request = send.call_args.args[0]
            self.assertFalse(send.call_args.kwargs["allow_redirects"])
            self.assertEqual(send.call_args.kwargs["timeout"], 8)
            self.assertEqual(request.headers["Content-Encoding"], "aes128gcm")
            self.assertTrue(request.headers["Authorization"].startswith("vapid "))
            self.assertNotIn(b"notification", request.body)
        send.side_effect = Timeout("fixture")
        self.assertEqual(self.service.send(self.device, user_id=7, ttl=20).code, "NETWORK")
