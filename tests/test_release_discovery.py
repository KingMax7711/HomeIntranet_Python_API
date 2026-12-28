"""Progression privée testée sur des tables temporaires PostgreSQL."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

import auth
import release_discovery
import notification_service as notices
from database import Base, engine


class DiscoveryTests(unittest.TestCase):
    path = "/users/me/discovery/1.2.0"

    def setUp(self):
        self.assertIn(engine.url.host, ("localhost", "127.0.0.1", "::1"))
        self.assertNotIn(os.getenv("APP_RELEASE_STATUS", "").lower(), ("prod", "production"))
        conn = engine.connect()
        self.addCleanup(conn.close)
        self.addCleanup(conn.begin().rollback)
        sql = conn.exec_driver_sql
        self.assertIn(sql("SELECT inet_server_addr()").scalar(), ("127.0.0.1", "::1"))
        sql("SET LOCAL search_path TO pg_temp")
        sql("CREATE TEMP TABLE probe(id int)")
        self.assertTrue(sql("SELECT current_schema()").scalar().startswith("pg_temp_"))
        Base.metadata.create_all(conn, checkfirst=False)
        sql("INSERT INTO houses(id) VALUES(1),(2)")
        sql("INSERT INTO users(id,house_id) VALUES(1,1),(2,1),(3,2),(4,NULL)")
        db = Session(conn, autoflush=False, join_transaction_mode="create_savepoint")
        self.addCleanup(db.close)
        self.app = FastAPI(version="v1.2.0")
        self.app.include_router(release_discovery.router)
        self.app.dependency_overrides[auth.get_db] = lambda: db
        self.db = db
        self.sql = sql
        self.user = SimpleNamespace(id=1, house_id=1)
        self.app.dependency_overrides[auth.get_current_user] = lambda: self.user
        self.client = TestClient(self.app)
        self.addCleanup(self.client.close)

    def save(self, status, revision=None, step_id=None):
        data = {"status": status, "revision": revision, "step_id": step_id}
        result = self.client.put(self.path, json=data)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertIn("no-store", result.headers["cache-control"])
        return result.json()

    def test_isolation_and_no_house(self):
        self.assertIsNone(self.client.get(self.path).json())
        self.save("seen")
        expected = self.save("paused", 1, "push")
        for user_id in (2, 3, 4):
            self.user.id = user_id
            self.assertIsNone(self.client.get(self.path).json())
            self.assertEqual(self.save("seen")["revision"], 1)
        self.user.id = 1
        self.assertEqual(self.client.get(self.path).json(), expected)
        self.assertEqual(self.save("seen"), expected)
        self.app.version = "1.3.0"
        self.assertIsNone(self.client.get("/users/me/discovery/1.3.0").json())
        self.assertEqual(self.client.get(self.path).status_code, 404)
        self.app.version = "1.2.0"
        self.assertEqual(self.client.get(self.path).json(), expected)

    def test_progress_conflicts_and_replay(self):
        self.save("seen")
        paused = self.save("paused", 1)
        self.assertEqual(paused["revision"], 2)
        second = self.save("paused", 2, "push")
        self.assertEqual(self.save("paused", 2, "push"), second)
        stale = self.client.put(self.path, json={"status": "paused", "revision": 2, "step_id": "shared-fridge"})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.client.get(self.path).json(), second)
        completed = self.save("completed", 3)
        self.assertEqual(completed, {"release_key": "1.2.0", "status": "completed", "step_id": None, "revision": 4})
        self.assertEqual(self.save("paused", 3, "push"), completed)
        self.assertEqual(self.save("completed", 3), completed)
        self.assertEqual(self.save("seen"), completed)

    def test_preview_and_mismatched_release(self):
        preview = "/users/me/discovery/preview"
        with patch.dict(os.environ, APP_RELEASE_STATUS="dev"):
            self.assertEqual(self.client.put(preview, json={"status": "seen"}).status_code, 200)
            self.assertIsNone(self.client.get(self.path).json())
        with patch.dict(os.environ, APP_RELEASE_STATUS="prod"):
            for key in ("preview", "1.0.0", "2.0.0", "dev"):
                response = self.client.put("/users/me/discovery/" + key, json={"status": "seen"})
                self.assertEqual(response.status_code, 404)
            self.app.version = "1.2.3-beta"
            self.assertEqual(self.client.get("/users/me/discovery/1.2.3-beta").status_code, 404)

    def test_only_first_open_notifies_the_authenticated_account(self):
        path = self.path + "/open"
        self.assertIsNone(self.client.get(self.path).json())
        first = self.client.post(path)
        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.json()["opened"])
        self.assertTrue(first.json()["notified"])
        self.assertEqual(first.json()["progress"]["status"], "paused")
        self.assertFalse(self.client.post(path).json()["opened"])
        self.assertEqual(len(notices.inbox(self.db, 1, module="release")), 1)
        item = notices.inbox(self.db, 1)[0][0]
        self.assertEqual((item.module, item.target, item.payload), ("release", "release.notes", {"version": [1, 2, 0]}))
        self.assertEqual([notices.unread_count(self.db, uid) for uid in (1, 2, 3)], [1, 0, 0])
        self.assertEqual(self.sql("SELECT count(*) FROM push_deliveries").scalar(), 0)
        self.save("paused", 1, "push")
        self.assertEqual(notices.unread_count(self.db, 1), 1)
        self.save("completed", 2)
        self.assertEqual(notices.unread_count(self.db, 1), 0)
        self.assertFalse(self.client.post(path).json()["opened"])
        self.user.id = 2
        self.assertTrue(self.client.post(path).json()["opened"])
        self.assertEqual(notices.unread_count(self.db, 2), 1)
        self.save("seen")
        self.assertEqual(notices.unread_count(self.db, 2), 0)
        self.assertEqual(len(notices.inbox(self.db, 1)), 1)

    def test_shopping_blocks_the_tour_and_viewing_notes_prevents_an_announcement(self):
        self.sql("INSERT INTO shopping_lists(id,house_id,status) VALUES (10,1,'in_progress')")
        path = self.path + "/open"
        self.assertFalse(self.client.post(path).json()["opened"])
        self.assertIsNone(self.client.get(self.path).json())
        self.sql("UPDATE shopping_lists SET status='completed' WHERE id=10")
        self.save("seen")
        self.assertFalse(self.client.post(path).json()["opened"])
        self.assertFalse(notices.inbox(self.db, 1))
        self.user.id = 4
        self.user.house_id = None
        result = self.client.post(path).json()
        self.assertTrue(result["opened"])
        self.assertFalse(result["notified"])
        self.assertFalse(notices.inbox(self.db, 4))
        self.assertEqual(self.client.post("/users/me/discovery/9.9.9/open").status_code, 404)

    def test_authentication_and_invalid_data(self):
        for payload in ({"status": "seen", "user_id": 3}, {"status": "whatever"},
                        {"status": "completed", "revision": 1, "step_id": "push"},
                        {"status": "paused", "revision": 1, "step_id": "/settings"},
                        {"status": "paused", "revision": 1, "step_id": "x" * 65},
                        {"status": "paused"}, {"status": "completed", "revision": True}):
            self.assertEqual(self.client.put(self.path, json=payload).status_code, 422)
        self.assertIsNone(self.client.get(self.path).json())
        del self.app.dependency_overrides[auth.get_current_user]
        self.assertEqual(self.client.post(self.path + "/open").status_code, 401)
        self.assertEqual(self.client.get(self.path).status_code, 401)
        self.assertEqual(self.client.put(self.path, json={"status": "seen"}).status_code, 401)
