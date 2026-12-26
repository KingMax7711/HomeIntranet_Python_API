"""Profil de session avec l'application FastAPI isolée, sans base ni workers."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

import users


class AppVersionTests(unittest.TestCase):
    def setUp(self):
        self.app = FastAPI(version="1.2.3")
        self.app.include_router(users.router)
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)
        logger = patch.object(users, "api_log")
        logger.start()
        self.addCleanup(logger.stop)

    def profile(self):
        user = SimpleNamespace(
            id=3, first_name="camille", last_name="test", email="test@example.invalid",
            privileges="user", house_id=4, token_version=17,
        )
        self.app.dependency_overrides[users.get_current_user] = lambda: user
        response = self.client.get("/users/me")
        self.assertEqual(response.status_code, 200)
        return response.json()

    def test_only_the_public_profile_and_current_app_version_are_returned(self):
        self.assertEqual(self.profile(), {
            "id": 3, "first_name": "camille", "last_name": "test", "email": "test@example.invalid",
            "inscription_date": None, "privileges": "user", "house_id": 4, "app_version": "1.2.3",
        })
        self.app.version = " 1.10.0 "
        self.assertEqual(self.profile()["app_version"], "1.10.0")

    def test_missing_version_does_not_prevent_login(self):
        for version in ("Unknown", "  ", "unknown"):
            with self.subTest(version=version):
                self.app.version = version
                self.assertIsNone(self.profile()["app_version"])

    def test_profile_still_requires_authentication(self):
        self.assertEqual(self.client.get("/users/me").status_code, 401)
