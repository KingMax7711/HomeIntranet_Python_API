"""Parcours HTTP réels sur PostgreSQL local temporaire, sans démarrer les workers."""
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
import os
import secrets
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import auth
import users
from api_errors import install_error_handlers
from database import Base, engine
from models import House, PushSettings, Users


@unittest.skipUnless(os.getenv("TEST_AUTH_LOCAL") == "1", "Tests de session PostgreSQL sur demande")
class SessionTests(unittest.TestCase):
    def setUp(self):
        self.assertIn(os.getenv("APP_RELEASE_STATUS", "").lower(), ("dev", "development", "test"))
        self.assertIn(engine.url.host, ("localhost", "127.0.0.1", "::1"))
        conn = engine.connect()
        self.addCleanup(conn.close)
        self.addCleanup(conn.begin().rollback)
        sql = conn.exec_driver_sql
        self.assertIn(sql("SELECT inet_server_addr()").scalar(), ("127.0.0.1", "::1"))
        sql("SET LOCAL search_path TO pg_temp")
        sql("CREATE TEMP TABLE probe(id int)")
        self.assertTrue(sql("SELECT current_schema()").scalar().startswith("pg_temp_"))
        Base.metadata.create_all(conn, tables=[House.__table__, Users.__table__, PushSettings.__table__],
                                 checkfirst=False)

        # Deux sessions (auth et users) sur une seule connexion temporaire.
        # Aucun SAVEPOINT imbriqué : la fermeture de la session de lecture
        # annulerait aussi les écritures de l'autre. La transaction externe
        # est toujours annulée à la fin du test.
        def db():
            with Session(conn, autoflush=False, join_transaction_mode="rollback_only") as session:
                yield session

        self.app = FastAPI(version="1.2.0")
        install_error_handlers(self.app)
        for module in (auth, users):
            self.app.include_router(module.router)
            self.app.dependency_overrides[module.get_db] = db
            self.enterContext(patch.object(module, "api_log"))
        self.enterContext(patch.object(auth, "SECRET_KEY", secrets.token_hex(32)))
        self.enterContext(patch.object(auth, "COOKIE_SECURE", True))
        self.enterContext(patch.object(auth, "COOKIE_SAMESITE", "none"))
        self.email = "session@example.invalid"
        self.password = secrets.token_urlsafe(24) + "+&="
        self.pc = self.device()

    def device(self):
        client = TestClient(self.app, base_url="https://nestboard.test")
        self.addCleanup(client.close)
        return client

    def register(self, client=None, **changes):
        data = dict(first_name="Test", last_name="Session", email=self.email, password=self.password,
                    accepted_cgu=True, accepted_privacy=True)
        return (client if client is not None else self.pc).post("/auth/register", json={**data, **changes})

    def login(self, client, password=None, email=None):
        return client.post("/auth/token", data={"username": email or self.email,
                                                 "password": password or self.password})

    def accept(self, client, response):
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(set(body), {"access_token", "token_type"})
        self.assertEqual(body["token_type"], "bearer")
        self.assertTrue(isinstance(body["access_token"], str) and body["access_token"])
        client.headers["Authorization"] = "Bearer " + body["access_token"]

    def error(self, response, status, code):
        self.assertEqual(response.status_code, status)
        self.assertEqual(response.json()["code"], code)
        self.assertIn("no-store", response.headers["cache-control"])
        self.assertNotIn("access_token", response.json())
        self.assertFalse(self.password in response.text or self.email in response.text)
        self.assertNotIn("set-cookie", response.headers)

    def signed_in_devices(self):
        self.accept(self.pc, self.register())
        phone = self.device()
        self.accept(phone, self.login(phone))
        return self.pc, phone

    def assert_revoked(self, devices):
        for client in devices:
            self.error(client.get("/users/me"), 403, "session_expired")
            self.error(client.post("/auth/refresh"), 403, "session_expired")

    def change_password(self, current, new):
        return self.pc.post("/users/update_password",
                            json={"current_password": current, "new_password": new})

    def test_https_cookie_and_profile_on_register_and_login(self):
        for client, action in ((self.pc, self.register), (self.device(), self.login)):
            response = action(client)
            self.accept(client, response)
            cookie = SimpleCookie(response.headers["set-cookie"])["refresh_token"]
            self.assertTrue(cookie["secure"] and cookie["httponly"])
            self.assertEqual(cookie["samesite"].lower(), "none")
            self.assertEqual(cookie["path"], "/")
            self.assertEqual(int(cookie["max-age"]), 30 * 86400)
            self.assertFalse(cookie.value in response.text)
            me = client.get("/users/me")
            self.assertEqual(me.status_code, 200)
            self.assertEqual(me.json()["email"], self.email)
            self.assertEqual(me.json()["app_version"], "1.2.0")
            self.assertTrue({"password", "token_version", "refresh_token"}.isdisjoint(me.json()))

    def test_failed_registration_never_opens_a_session(self):
        for field in ("accepted_cgu", "accepted_privacy"):
            response = self.register(**{field: False})
            self.assertEqual(response.status_code, 400)
            self.assertFalse(self.pc.cookies)
        self.accept(self.pc, self.register())
        other = self.device()
        self.error(self.register(other), 400, "email_taken")
        self.error(other.post("/auth/refresh"), 401, "session_expired")

    def test_login_preserves_special_characters_in_both_form_encodings(self):
        self.password += " été ;%+"
        self.accept(self.pc, self.register())
        fields = {"username": self.email, "password": self.password}
        for encoding, body in (
            ("urlencoded", {"data": fields}),
            ("multipart", {"files": {name: (None, value) for name, value in fields.items()}}),
        ):
            with self.subTest(encoding=encoding):
                client = self.device()
                self.accept(client, client.post("/auth/token", **body))
                self.accept(client, client.post("/auth/refresh"))
                self.assertEqual(client.get("/users/me").status_code, 200)

    def test_bad_credentials_and_missing_fields(self):
        self.accept(self.pc, self.register())
        other = self.device()
        for response in (self.login(other, password=secrets.token_urlsafe()),
                         self.login(other, email="unknown@example.invalid")):
            self.error(response, 401, "invalid_credentials")
            self.assertEqual(response.headers["www-authenticate"], "Bearer")
        self.error(other.post("/auth/token", data={"password": self.password}), 422, "validation_error")
        self.assertEqual(self.pc.get("/users/me").status_code, 200)

    def test_anonymous_and_reload_with_cookie_only(self):
        self.error(self.pc.get("/users/me"), 401, "session_required")
        self.error(self.pc.post("/auth/refresh"), 401, "session_expired")
        self.accept(self.pc, self.register())
        user_id = self.pc.get("/users/me").json()["id"]
        del self.pc.headers["Authorization"]
        self.error(self.pc.get("/users/me"), 401, "session_required")
        self.accept(self.pc, self.pc.post("/auth/refresh"))
        self.assertEqual(self.pc.get("/users/me").json()["id"], user_id)

    def test_expiry_and_renewal(self):
        # Décaler uniquement l'horloge d'émission. La vérification et les
        # durées configurées restent celles de l'application.
        self.accept(self.pc, self.register())
        for age in (timedelta(minutes=14), timedelta(minutes=16), timedelta(days=29), timedelta(days=31)):
            with self.subTest(age=age):
                client = self.device()
                with patch.object(auth, "datetime", wraps=datetime) as clock:
                    clock.utcnow.return_value = datetime.now(timezone.utc).replace(tzinfo=None) - age
                    response = self.login(client)
                self.accept(client, response)
                if age < timedelta(minutes=15):
                    self.assertEqual(client.get("/users/me").status_code, 200)
                else:
                    self.error(client.get("/users/me"), 401, "session_expired")
                renewal = client.post("/auth/refresh")
                if age > timedelta(days=30):
                    self.error(renewal, 401, "session_expired")
                else:
                    self.accept(client, renewal)
                    self.assertEqual(client.get("/users/me").status_code, 200)

    def test_local_logout_is_idempotent_and_preserves_second_device(self):
        pc, phone = self.signed_in_devices()
        del pc.headers["Authorization"]
        for _ in range(2):
            response = pc.post("/auth/logout")
            self.assertEqual(response.status_code, 200)
            self.assertEqual(SimpleCookie(response.headers["set-cookie"])["refresh_token"]["max-age"], "0")
            self.assertNotIn("refresh_token", pc.cookies)
            self.error(pc.post("/auth/refresh"), 401, "session_expired")
        self.accept(phone, phone.post("/auth/refresh"))
        self.assertEqual(phone.get("/users/me").status_code, 200)

    def test_end_all_sessions_then_sign_in_again(self):
        devices = self.signed_in_devices()
        neighbor = self.device()
        self.accept(neighbor, self.register(neighbor, email="neighbor@example.invalid",
                                            password=secrets.token_urlsafe()))
        self.assertEqual(self.pc.post("/users/end_all_sessions").status_code, 200)
        self.assert_revoked(devices)
        self.assertEqual(neighbor.get("/users/me").status_code, 200)
        self.accept(neighbor, neighbor.post("/auth/refresh"))
        self.accept(self.pc, self.login(self.pc))
        self.assertEqual(self.pc.get("/users/me").status_code, 200)
        self.assert_revoked(devices[1:])

    def test_password_change_ends_both_sessions(self):
        devices = self.signed_in_devices()
        new = secrets.token_urlsafe()
        self.assertEqual(self.change_password(self.password, new).status_code, 200)
        self.assert_revoked(devices)
        client = self.device()
        self.error(self.login(client), 401, "invalid_credentials")
        self.accept(client, self.login(client, password=new))
        self.assertEqual(client.get("/users/me").status_code, 200)

    def test_rejected_password_changes_preserve_sessions(self):
        devices = self.signed_in_devices()
        for current, new, code in ((secrets.token_urlsafe(), secrets.token_urlsafe(), "wrong_password"),
                                   (self.password, self.password, "password_unchanged"),
                                   (self.password, secrets.token_hex(2), "password_short")):
            self.error(self.change_password(current, new), 400, code)
        for client in devices:
            self.assertEqual(client.get("/users/me").status_code, 200)
            self.accept(client, client.post("/auth/refresh"))
