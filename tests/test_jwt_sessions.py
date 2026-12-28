"""Contrat des deux usages JWT avec clé éphémère, sans accès à PostgreSQL."""
import secrets
from time import time
import unittest
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
import jwt

import auth
import users
from api_errors import install_error_handlers
from models import Users


class TokenUseTests(unittest.TestCase):
    def setUp(self):
        self.key = secrets.token_hex(32)
        self.enterContext(patch.object(auth, "SECRET_KEY", self.key))
        self.enterContext(patch.object(auth, "api_log"))
        self.enterContext(patch.object(users, "api_log"))
        self.user = Users(id=7, email="session@example.invalid", first_name="Test", last_name="Session",
                          token_version=0, privileges="user")
        self.db = Mock()
        self.lookup = self.db.query.return_value.filter.return_value.first
        self.lookup.return_value = self.user
        app = FastAPI()
        install_error_handlers(app)
        app.include_router(auth.router)
        app.include_router(users.router)
        app.dependency_overrides[auth.get_db] = lambda: self.db
        app.dependency_overrides[users.get_db] = lambda: self.db
        self.client = TestClient(app, base_url="https://nestboard.test")
        self.addCleanup(self.client.close)
        args = (self.user.email, self.user.id, self.user.token_version)
        self.access = auth.create_access_token(*args)
        self.refresh = auth.create_refresh_token(*args)

    def request(self, use, token):
        if use == "access":
            return self.client.get("/users/me", headers={"Authorization": "Bearer " + token})
        return self.client.post("/auth/refresh", headers={"Cookie": "refresh_token=" + token})

    def assert_rejected(self, use, token, status=401):
        response = self.request(use, token)
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.json()["code"], "session_expired")
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertNotIn("access_token", response.json())
        self.assertNotIn("set-cookie", response.headers)
        self.assertFalse(token in response.text or self.user.email in response.text)
        if use == "access" and status == 401:
            self.assertEqual(response.headers.get("www-authenticate"), "Bearer")

    def test_issued_types_and_lifetimes(self):
        for token, use, seconds in ((self.access, "access", 900), (self.refresh, "refresh", 30 * 86400)):
            claims = jwt.decode(token, self.key, algorithms=[auth.ALGORITHM])
            self.assertEqual(claims["token_type"], use)
            self.assertEqual(claims["ver"], 0)
            self.assertAlmostEqual(claims["exp"] - time(), seconds, delta=5)

    def test_refresh_issues_only_an_access_token(self):
        response = self.request("refresh", self.refresh)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["token_type"], "bearer")
        self.assertNotIn("set-cookie", response.headers)
        renewed = response.json()["access_token"]
        self.assertEqual(self.request("access", renewed).json()["id"], self.user.id)
        self.assert_rejected("refresh", renewed)

    def test_uses_are_mutually_exclusive(self):
        self.assert_rejected("access", self.refresh)
        self.assert_rejected("refresh", self.access)
        self.db.query.assert_not_called()

    def test_missing_claims_including_old_untyped_sessions(self):
        for use, sample in (("access", self.access), ("refresh", self.refresh)):
            for field in ("token_type", "ver", "exp", "id", "sub"):
                with self.subTest(use=use, missing=field):
                    claims = jwt.decode(sample, self.key, algorithms=[auth.ALGORITHM])
                    del claims[field]
                    self.assert_rejected(use, jwt.encode(claims, self.key, algorithm=auth.ALGORITHM))
        self.db.query.assert_not_called()

    def test_invalid_claims_are_not_coerced(self):
        for use, sample in (("access", self.access), ("refresh", self.refresh)):
            for field, value in (("ver", None), ("ver", False), ("ver", "0"), ("ver", -1),
                                 ("id", True), ("sub", ""), ("token_type", "other"),
                                 ("exp", None), ("exp", int(time()) - 1)):
                with self.subTest(use=use, field=field, value=value):
                    claims = jwt.decode(sample, self.key, algorithms=[auth.ALGORITHM])
                    claims[field] = value
                    self.assert_rejected(use, jwt.encode(claims, self.key, algorithm=auth.ALGORITHM))
        self.db.query.assert_not_called()

    def test_session_tokens_only_accept_the_configured_hs256_algorithm(self):
        for use, sample in (("access", self.access), ("refresh", self.refresh)):
            with self.subTest(use=use):
                claims = jwt.decode(sample, self.key, algorithms=["HS256"])
                other = jwt.encode(claims, self.key, algorithm="HS384")
                self.assert_rejected(use, other)
        self.db.query.assert_not_called()

    def test_unreadable_tokens_are_unauthorized(self):
        for use in ("access", "refresh"):
            with self.subTest(use=use):
                self.assert_rejected(use, "invalid-session")
        self.db.query.assert_not_called()

    def test_different_signing_key_is_rejected(self):
        with patch.object(auth, "SECRET_KEY", secrets.token_hex(32)):
            self.assert_rejected("access", self.access)
            self.assert_rejected("refresh", self.refresh)
        self.db.query.assert_not_called()

    def test_session_revocation_preserves_forbidden_status(self):
        self.user.token_version += 1
        self.assert_rejected("access", self.access, 403)
        self.assert_rejected("refresh", self.refresh, 403)

    def test_removed_account_requires_login_again(self):
        self.lookup.return_value = None
        self.assert_rejected("access", self.access)
        self.assert_rejected("refresh", self.refresh)
