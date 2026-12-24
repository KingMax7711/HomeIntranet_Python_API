"""Tests PostgreSQL locaux sur tables temporaires, sans toucher aux tables applicatives."""
import os
import unittest

from sqlalchemy.orm import Session

from database import Base, engine
from models import NotificationPreference
import notification_service as service


@unittest.skipUnless(os.getenv("TEST_NOTIFICATIONS_LOCAL") == "1", "PostgreSQL local sur demande")
class NotificationTests(unittest.TestCase):
    def setUp(self):
        self.assertIn(engine.url.host, ("localhost", "127.0.0.1", "::1"))
        self.assertNotIn(os.getenv("APP_RELEASE_STATUS", "").lower(), ("prod", "production"))
        conn = engine.connect()
        self.addCleanup(conn.close)
        self.addCleanup(conn.begin().rollback)
        self.sql = conn.exec_driver_sql
        self.assertIn(self.sql("SELECT inet_server_addr()").scalar(), ("127.0.0.1", "::1"))
        self.sql("SET LOCAL search_path TO pg_temp")
        self.sql("CREATE TEMP TABLE probe(id int)")
        self.assertTrue(self.sql("SELECT current_schema()").scalar().startswith("pg_temp_"))
        Base.metadata.create_all(conn, checkfirst=False)
        self.sql("INSERT INTO houses(id,name) VALUES (1,'A'),(2,'B')")
        self.sql("INSERT INTO users(id,house_id) VALUES (1,1),(2,1),(3,1),(4,2)")
        self.db = Session(conn, autoflush=False)
        self.addCleanup(self.db.close)

    def send(self, **kwargs):
        options = dict(house_id=1, kind="house.joined", title="Test", message="Test",
                       event_key="join:1", actor_id=1)
        return service.publish(self.db, **{**options, **kwargs})

    def test_isolation(self):
        nid = self.send()
        self.assertIsNone(self.send())
        self.assertEqual([service.unread_count(self.db, u) for u in range(1, 5)], [0, 1, 1, 0])
        self.assertFalse(service.mark_read(self.db, 4, nid))
        self.assertFalse(service.dismiss(self.db, 1, nid))
        self.assertTrue(service.mark_read(self.db, 2, nid))
        self.assertEqual(service.inbox(self.db, 2, unread_only=True), [])
        self.assertTrue(service.dismiss(self.db, 2, nid))
        self.assertEqual(service.inbox(self.db, 2), [])
        self.assertEqual(service.mark_all_read(self.db, 3), 1)
        self.sql("UPDATE users SET house_id=2 WHERE id=3")
        self.assertEqual(service.inbox(self.db, 3), [])
        self.assertFalse(service.dismiss(self.db, 3, nid))

    def test_preferences(self):
        self.db.add(NotificationPreference(user_id=2, type="house.joined", enabled=False))
        self.assertIsNone(self.send(recipient_ids=[1, 2]))
        self.assertIsNone(self.send(recipient_ids=[]))
        self.assertIsNotNone(self.send(recipient_ids=[2, 3, 3]))
        self.assertEqual(service.unread_count(self.db, 2), 0)
        self.assertEqual(service.unread_count(self.db, 3), 1)

    def test_invalid_targets(self):
        for opts in (dict(actor_id=4), dict(recipient_ids=[2, 4]), dict(kind="https://invalid"),
                     dict(resource_ids=[1]), dict(kind="fridge.item", resource_ids=[True])):
            with self.assertRaises(ValueError):
                self.send(**opts)

    def test_redirects(self):
        self.sql("INSERT INTO products(id,name) VALUES(1,'test')")
        self.sql("INSERT INTO fridges(id,house_id,name) VALUES(1,1,'A'),(2,2,'B')")
        self.sql("INSERT INTO fridge_items(id,fridge_id,product_id) VALUES(1,1,1),(2,2,1)")
        self.sql("INSERT INTO shopping_lists(id,house_id,status) VALUES(1,1,'completed')")
        with self.assertRaises(ValueError):
            self.send(kind="fridge.expiry", resource_ids=[1, 2])
        self.send(kind="fridge.expiry", resource_ids=[1], actor_id=None)
        self.send(kind="shopping.completed", resource_ids=[1])
        rows = service.inbox(self.db, 2)
        self.assertEqual([(n.target, n.payload) for n, _ in rows], [
            ("fridge.import", {"shopping_list_id": 1}), ("fridge.filtered", {"item_ids": [1]})])

    def test_retention(self):
        self.send()
        self.sql("UPDATE notifications SET created_at=now()-interval '91 days'")
        self.send(event_key="join:2")
        self.assertEqual(service.purge_expired(self.db), 1)
        self.assertEqual(service.unread_count(self.db, 2), 1)

    def client(self, uid=None):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from auth import create_access_token, get_db
        from notifications import router

        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_db] = lambda: self.db
        client = TestClient(app)
        self.addCleanup(client.close)
        if uid is not None:
            email = f"member{uid}@example.invalid"
            self.sql("UPDATE users SET email=%s WHERE id=%s", (email, uid))
            token = create_access_token(email, uid, 0)
            client.headers["Authorization"] = f"Bearer {token}"
        return client

    def test_api_auth_and_limits(self):
        anonymous = self.client()
        for method, suffix in (("GET", ""), ("GET", "/unread-count"), ("PATCH", "/read-all"),
                               ("PATCH", "/1/read"), ("DELETE", "/1")):
            self.assertEqual(anonymous.request(method, "/notifications" + suffix).status_code, 401)
        client = self.client(2)
        for query in ("limit=0", "limit=101", "offset=-1"):
            self.assertEqual(client.get("/notifications?" + query).status_code, 422)
        self.assertEqual(client.delete("/notifications/0").status_code, 422)
        self.assertEqual(client.post("/notifications").status_code, 405)

    def test_api_pages_and_read(self):
        first = self.send()
        last = self.send(event_key="join:2")
        client = self.client(2)
        page = client.get("/notifications?limit=1")
        self.assertEqual(page.headers["cache-control"], "private, no-store")
        self.assertTrue(page.json()["has_more"])
        self.assertEqual(page.json()["unread_count"], 2)
        item = page.json()["items"][0]
        self.assertEqual(item["id"], last)
        self.assertNotIn("event_key", item)
        self.assertNotIn("house_id", item)
        self.assertEqual(item["target"], "house.members")
        self.assertEqual(client.get("/notifications?offset=1").json()["items"][0]["id"], first)
        for _ in range(2):
            self.assertEqual(client.patch(f"/notifications/{last}/read").status_code, 204)
        unread = client.get("/notifications?unread_only=true").json()
        self.assertEqual([x["id"] for x in unread["items"]], [first])
        self.assertEqual(client.patch("/notifications/read-all").json(), {"updated": 1})
        self.assertEqual(client.patch("/notifications/read-all").json(), {"updated": 0})
        self.assertEqual(client.get("/notifications/unread-count").json()["unread_count"], 0)
        self.assertEqual(service.unread_count(self.db, 3), 2)

    def test_api_private_dismissal(self):
        nid = self.send()
        path = f"/notifications/{nid}"
        for uid in (1, 4):
            other = self.client(uid)
            self.assertEqual(other.get("/notifications?user_id=2").json()["items"], [])
            self.assertEqual(other.patch(path + "/read").status_code, 404)
            self.assertEqual(other.delete(path).status_code, 404)
        client = self.client(2)
        self.assertEqual(client.delete(path).status_code, 204)
        self.assertEqual(client.patch(path + "/read").status_code, 404)
        self.assertEqual(client.get("/notifications").json()["items"], [])
        self.assertEqual(service.unread_count(self.db, 3), 1)

    def test_api_unread_is_personal(self):
        path = f"/notifications/{self.send()}"
        client = self.client(2)
        for uid in (2, 3):
            self.assertEqual(self.client(uid).patch(path + "/read").status_code, 204)
        self.assertEqual(self.client().patch(path + "/unread").status_code, 401)
        self.assertEqual(self.client(4).patch(path + "/unread").status_code, 404)
        for _ in range(2):
            self.assertEqual(client.patch(path + "/unread").status_code, 204)
        self.assertEqual(service.unread_count(self.db, 2), 1)
        self.assertEqual(service.unread_count(self.db, 3), 0)
        self.assertEqual(client.delete(path).status_code, 204)
        self.assertEqual(client.patch(path + "/unread").status_code, 404)

    def test_api_module_before_pagination_and_retention(self):
        old = self.send(event_key="old")
        first = self.send(event_key="first")
        self.send(event_key="second")
        self.sql("UPDATE notifications SET created_at=now()-interval '91 days' WHERE id=%s", (old,))
        self.sql("INSERT INTO shopping_lists(id,house_id,status) VALUES(1,1,'completed')")
        self.send(kind="shopping.completed", resource_ids=[1])
        client = self.client(2)
        url = "/notifications?module=house&limit=1"
        page = client.get(url).json()
        self.assertTrue(page["has_more"])
        self.assertEqual(page["unread_count"], 3)
        last = client.get(url + "&offset=1").json()
        self.assertFalse(last["has_more"])
        self.assertEqual(last["items"][0]["id"], first)
        client.patch(f"/notifications/{first}/read")
        self.assertFalse(client.get(url + "&unread_only=true").json()["has_more"])
        self.assertEqual(client.get("/notifications?module=unknown").status_code, 422)

    def test_api_personal_preferences(self):
        path = "/notifications/preferences"
        self.assertEqual(self.client().get(path).status_code, 401)
        self.assertEqual(self.client().patch(path, json={"display.toast": False}).status_code, 401)
        client = self.client(2)
        defaults = client.get(path).json()
        self.assertEqual(len(defaults), 9)
        self.assertEqual({k for k, v in defaults.items() if not v}, {"shopping.created", "fridge.item"})
        first = self.send()
        changes = {"house.joined": False, "display.toast": False}
        self.assertEqual(client.patch(path, json=changes).json(), defaults | changes)
        self.assertEqual(client.patch(path, json={"fridge.item": True}).json()["house.joined"], False)
        self.assertEqual(self.client(3).get(path).json(), defaults)
        self.send(event_key="another")
        summary = client.get("/notifications/unread-count").json()
        self.assertEqual(summary, {"unread_count": 1, "latest_id": first,
                                   "latest_unread_id": first, "toast_enabled": False})
        self.assertEqual(service.unread_count(self.db, 3), 2)
        client.patch(path, json={"house.joined": True})
        self.send(event_key="third")
        self.assertEqual(service.unread_count(self.db, 2), 2)

    def test_api_invalid_preferences_are_atomic(self):
        path = "/notifications/preferences"
        client = self.client(2)
        for changes in ({}, {"house.left": 0}, {"display.toast": "false"},
                        {"house.joined": False, "user_id": True}, {"house.left": None}):
            self.assertEqual(client.patch(path, json=changes).status_code, 422)
        self.assertEqual(client.get(path).json(), service.PREFERENCE_DEFAULTS)

    def test_stock_is_opt_in(self):
        self.sql("INSERT INTO products(id,name) VALUES(1,'test')")
        self.sql("INSERT INTO fridges(id,house_id,name) VALUES(1,1,'A')")
        self.sql("INSERT INTO fridge_items(id,fridge_id,product_id) VALUES(1,1,1)")
        self.assertIsNone(self.send(kind="fridge.item", resource_ids=[1]))
        self.client(2).patch("/notifications/preferences", json={"fridge.item": True})
        self.assertIsNotNone(self.send(kind="fridge.item", resource_ids=[1]))
        self.assertEqual(service.unread_count(self.db, 2), 1)
        self.assertEqual(service.unread_count(self.db, 3), 0)

    def event_client(self, uid=1):
        import admin
        from fridge import fridge_movements
        from shopping import houses, shopping_list, shopping_list_view
        from fridge import fridge_items
        client = self.client(uid)
        client.app.include_router(fridge_movements.router)
        for module in (houses, shopping_list, shopping_list_view, fridge_items, admin):
            client.app.include_router(module.router)
            client.app.dependency_overrides[module.get_db] = lambda: self.db
        return client

    def events(self, uid=2):
        return [(n.type, n.target) for n, _ in service.inbox(self.db, uid)]

    def test_shopping_update_is_scoped_to_house(self):
        client = self.event_client(1)
        self.sql("INSERT INTO shopping_lists(id,house_id,status) VALUES(1,1,'preparation'),(2,2,'preparation')")
        self.assertEqual(client.post("/shopping_lists/update/2", json={}).status_code, 404)
        self.assertEqual(client.post("/shopping_lists/update/1", json={}).status_code, 200)

    def test_house_changes_and_retries(self):
        self.sql("UPDATE houses SET invitation_code='test' WHERE id=1")
        client = self.event_client(4)
        for action in ("join/test", "join/test", "leave", "leave", "join/test"):
            self.assertEqual(client.post("/houses/" + action).status_code, 200)
        self.assertEqual([kind for kind, _ in self.events()], ["house.joined", "house.left", "house.joined"])
        self.assertEqual(self.events(4), [])
        self.assertEqual(self.sql("SELECT count(*) FROM houses").scalar(), 2)

    def test_shopping_start_retry_and_replacement(self):
        client = self.event_client()
        sync = "/shopping_list_view/shopping_list/synchronize"
        self.sql("INSERT INTO shopping_lists(id,house_id,status,version) VALUES(34,1,'preparation',3)")
        old = client.get(sync)
        self.assertEqual(old.json()["id"], 34)
        headers = {"If-None-Match": old.headers["etag"]}
        self.assertEqual(client.get(sync, headers=headers).status_code, 304)
        self.sql("UPDATE shopping_lists SET status='completed' WHERE id=34")
        self.sql("INSERT INTO shopping_lists(id,house_id,status,version) VALUES(35,1,'preparation',3)")
        new = client.get(sync, headers=headers)
        self.assertEqual(new.status_code, 200)
        self.assertEqual(new.json()["id"], 35)
        self.assertNotEqual(new.headers["etag"], old.headers["etag"])
        start = "/shopping_lists/set_in_progress/"
        self.assertEqual(client.post(start + "34").status_code, 409)
        self.assertEqual(client.get(sync).json()["status"], "preparation")
        self.assertEqual(self.event_client(4).post(start + "35").status_code, 403)
        for _ in range(2):
            started = client.post(start + "35")
            self.assertEqual(started.status_code, 200)
            self.assertEqual(started.json()["version"], 4)
        self.assertEqual(self.events(), [("shopping.started", "shopping.active")])
        self.assertEqual(client.get(sync).json()["status"], "in_progress")

    def test_shopping_notifications(self):
        self.sql("INSERT INTO products(id,name,fridge_product) VALUES(1,'Lait',true)")
        client = self.event_client()
        service.update_preferences(self.db, 2, {"shopping.created": True})
        path = "/shopping_lists/"
        key = client.post(path + "create_fresh", json={}).json()["id"]
        self.assertEqual(self.events(3), [])
        self.assertEqual(client.post(path + f"set_in_progress/{key}").status_code, 200)
        self.sql("INSERT INTO shopping_list_items(product_id,shopping_list_id,status) VALUES(1,%s,'found')", (key,))
        for _ in range(2):
            self.assertEqual(client.post(path + f"close/{key}").status_code, 200)
        self.assertEqual(self.events(), [("shopping.completed", "fridge.import"),
                                         ("shopping.started", "shopping.active"),
                                         ("shopping.created", "shopping.active")])
        self.assertEqual(self.events(1), [])
        self.assertEqual(self.events(4), [])
        self.assertEqual(client.post(path + f"create_from_old/{key}", json={}).status_code, 200)
        self.assertEqual(client.post(path + "close_all_current").status_code, 200)
        self.assertEqual(self.events()[:2], [("shopping.completed", "shopping.history"),
                                             ("shopping.created", "shopping.active")])

    def stock_fixture(self):
        self.sql("INSERT INTO products(id,name) VALUES(1,'Lait')")
        self.sql("INSERT INTO fridges(id,house_id,name) VALUES(1,1,'A'),(2,1,'B'),(3,2,'C')")
        self.sql("INSERT INTO fridge_items(fridge_id,product_id,quantity) VALUES(1,1,1),(2,1,2),(3,1,10)")
        service.update_preferences(self.db, 2, {"fridge.item": True, "shopping.created": True})
        return self.event_client()

    def test_stock_threshold_across_fridges(self):
        client = self.stock_fixture()
        self.sql("INSERT INTO fridge_product_preferences(house_id,product_id,minimum_quantity) VALUES(1,1,1)")
        self.assertEqual(client.post("/fridge_items/discard/1", json={"version": 1}).status_code, 200)
        self.assertEqual(self.events(), [])
        result = client.post("/fridge_items/consume/2", json={"version": 1}).json()
        self.assertEqual(self.events(), [("fridge.item", "fridge.details")])
        self.assertEqual(client.post("/fridge_items/consume/2", json={"version": 1}).status_code, 409)
        self.assertEqual(client.post("/fridge_items/consume/2", json={"version": result["version"]}).status_code, 200)
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.events(3), [])
        self.assertEqual(self.events(4), [])

    def test_visual_low_then_finished_and_restock(self):
        client = self.stock_fixture()
        self.sql("UPDATE fridge_items SET tracking_mode='visual', consumption_state='opened' WHERE id=1")
        client.post("/fridge_items/consume/2", json={"version": 1, "quantity": 2})
        self.assertEqual(self.events(), [])
        low = client.post("/fridge_items/change_state/1", json={"version": 1, "consumption_state": "low"}).json()
        self.assertEqual(self.events(), [("fridge.item", "fridge.details")])
        end = client.post("/fridge_items/consume/1", json={"version": low["version"]}).json()
        self.assertEqual(len(self.events()), 1)
        response = client.post("/fridge_items/restock", json={
            "movement_id": end["movement_id"], "list_id": None, "quantity": 1, "create_list": True})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.events()[0], ("shopping.created", "shopping.active"))

    def test_empty_stock(self):
        client = self.stock_fixture()
        client.post("/fridge_items/consume/2", json={"version": 1, "quantity": 2})
        client.post("/fridge_items/discard/1", json={"version": 1})
        self.assertEqual(self.events(), [("fridge.item", "fridge.home")])

    def test_admin_removal(self):
        client = self.event_client()
        path = "/admin/kick_user_from_house/3"
        self.assertEqual(client.post(path).status_code, 403)
        self.sql("UPDATE users SET privileges='owner' WHERE id=1")
        self.db.expire_all()
        self.assertEqual(client.post(path).status_code, 200)
        self.assertEqual(self.events(), [("house.left", "house.members")])
        self.assertEqual(self.events(1), [])
        self.assertEqual(self.events(3), [])

    def test_manual_correction_and_delete(self):
        client = self.stock_fixture()
        self.sql("INSERT INTO fridge_product_preferences(house_id,product_id,minimum_quantity) VALUES(1,1,2)")
        response = client.post("/fridge_items/update/2", json={"version": 1, "quantity": 1})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.events(), [("fridge.item", "fridge.filtered")])
        self.assertEqual(client.delete("/fridge_items/1?version=1").status_code, 200)
        self.assertEqual(len(self.events()), 1)

    def test_undo_retracts_alert(self):
        client = self.stock_fixture()
        client.post("/fridge_items/consume/2", json={"version": 1, "quantity": 2})
        event = client.post("/fridge_items/discard/1", json={"version": 1}).json()
        self.assertEqual(service.unread_count(self.db, 2), 1)
        self.assertEqual(client.post("/fridge_movements/undo/" + str(event["movement_id"])).status_code, 200)
        self.assertEqual(service.unread_count(self.db, 2), 0)
        self.assertEqual(len(self.events()), 1)

    def test_rollback_removes_list_and_notification_together(self):
        from models import Users
        from notification_events import shopping_event
        from shopping.preparation import fresh_list
        service.update_preferences(self.db, 2, {"shopping.created": True})
        with self.assertRaises(RuntimeError):
            with self.db.begin_nested():
                shopping_event(self.db, self.db.get(Users, 1), fresh_list(self.db, 1))
                self.assertEqual(self.events(), [("shopping.created", "shopping.active")])
                raise RuntimeError("Simulated operation failure")
        self.assertEqual(self.sql("SELECT count(*) FROM shopping_lists").scalar(), 0)
        self.assertEqual(self.events(), [])

    def tick(self, instant):
        from datetime import datetime
        from notification_scheduler import tick
        tick(self.db, datetime.fromisoformat(instant + "+00:00"))

    def dated_lots(self):
        self.sql("INSERT INTO products(id,name) VALUES(1,'Lait')")
        self.sql("INSERT INTO fridges(id,house_id,name) VALUES(1,1,'A'),(2,2,'B')")
        self.sql("""INSERT INTO fridge_items(id,fridge_id,product_id,quantity,expiration_date) VALUES
            (1,1,1,1,'2026-03-30'), (2,1,1,1,'2026-03-26'), (3,1,1,1,NULL),
            (4,1,1,1,'2026-04-15'), (5,2,1,1,'2026-03-27'), (6,1,1,1,'2026-03-27')""")
        self.sql("UPDATE fridge_items SET archived_at=now() WHERE id=6")

    def test_schedule_api(self):
        client = self.client(1)
        path = "/notifications/preferences?include_schedule=true"
        self.assertEqual(client.get(path).json()["digest_time"], "08:00")
        for value in ("8:00", "24:00", "09:60", "12:32:00", 1, True, None, " 12:00"):
            response = client.patch(path, json={"digest_time": value, "fridge.expiry": False})
            self.assertEqual(response.status_code, 422)
        self.assertTrue(client.get(path).json()["fridge.expiry"])
        for value in ("00:00", "23:59", "17:32"):
            self.assertEqual(client.patch(path, json={"digest_time": value}).json()["digest_time"], value)
        client.patch(path, json={"fridge.expiry": False})
        self.assertEqual(client.get(path).json()["digest_time"], "17:32")
        self.assertEqual(self.client(2).get(path).json()["digest_time"], "08:00")

    def test_personal_digest_and_catchup(self):
        self.dated_lots()
        client = self.client(1)
        client.patch("/notifications/preferences", json={"digest_time": "12:15"})
        service.update_preferences(self.db, 2, {"fridge.expiry": False})
        service.update_preferences(self.db, 3, {"fridge.expiry": False, "fridge.expired": False})
        self.tick("2026-03-27T06:59")
        self.assertEqual(self.events(), [])
        self.tick("2026-03-27T07:00")
        self.assertEqual(self.events(), [("fridge.expired", "fridge.filtered")])
        self.assertEqual(service.inbox(self.db, 2)[0][0].payload["item_ids"], [2])
        self.assertEqual(self.events(3), [])
        self.assertEqual(self.events(1), [])
        self.assertEqual(service.inbox(self.db, 4)[0][0].payload["item_ids"], [5])
        self.tick("2026-03-27T16:34")
        self.assertEqual(service.inbox(self.db, 1)[0][0].payload["item_ids"], [2, 1])
        self.sql("UPDATE fridge_items SET expiration_date='2026-03-28' WHERE id=1")
        client.patch("/notifications/preferences", json={"digest_time": "18:00"})
        self.tick("2026-03-27T17:00")
        self.assertEqual(len(self.events(1)), 1)
        self.tick("2026-03-28T17:00")
        self.assertEqual(len(self.events(1)), 2)

    def test_urgency_and_retention(self):
        self.dated_lots()
        self.tick("2026-03-27T07:01")
        self.tick("2026-03-28T07:01")
        self.tick("2026-03-29T06:01")
        self.assertEqual(len(self.events()), 1)
        self.tick("2026-03-30T06:00")
        self.assertEqual(len(self.events()), 2)
        self.tick("2026-03-31T06:00")
        self.assertEqual(len(self.events()), 3)
        self.sql("UPDATE notifications SET created_at=now()-interval '91 days'")
        self.tick("2026-04-01T06:00")
        self.assertEqual(self.sql("SELECT count(*) FROM notifications").scalar(), 0)
        self.assertEqual(self.sql("SELECT count(*) FROM notification_recipients").scalar(), 0)
        self.assertEqual(self.sql("SELECT count(*) FROM notification_deliveries WHERE user_id=2").scalar(), 4)

    def test_dst_gap_and_repeated_hour(self):
        self.dated_lots()
        self.sql("INSERT INTO notification_schedules(user_id,digest_time) VALUES(2,'02:30')")
        self.tick("2026-03-29T00:59")
        self.assertEqual(self.events(), [])
        self.tick("2026-03-29T01:00")
        self.assertEqual(len(self.events()), 1)
        self.sql("UPDATE fridge_items SET expiration_date='2026-10-25' WHERE id=1")
        self.tick("2026-10-25T00:30")
        self.tick("2026-10-25T01:30")
        self.assertEqual(len(self.events()), 2)

    def test_digest_failure_rolls_back_and_retries(self):
        from unittest.mock import patch
        self.dated_lots()
        with patch("notification_scheduler.api_log"), patch("notification_scheduler.publish", side_effect=ValueError):
            self.tick("2026-03-27T07:00")
        self.assertEqual(self.sql("SELECT count(*) FROM notification_deliveries").scalar(), 0)
        self.assertEqual(self.sql("SELECT count(*) FROM scheduler_runs WHERE status='failed'").scalar(), 4)
        self.tick("2026-03-27T07:01")
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.sql("SELECT count(*) FROM scheduler_runs WHERE status='failed'").scalar(), 0)

    def test_concurrent_worker_skips_locked_cycle(self):
        with engine.connect() as second:
            self.assertTrue(second.exec_driver_sql("SELECT pg_try_advisory_xact_lock(4109, 901)").scalar())
            self.tick("2026-03-27T09:00")
            self.assertEqual(self.sql("SELECT count(*) FROM scheduler_runs").scalar(), 0)
        self.tick("2026-03-27T09:01")
        self.assertEqual(self.sql("SELECT count(*) FROM scheduler_runs").scalar(), 5)


class SchedulerLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_startup_and_shutdown(self):
        import asyncio
        import threading
        from unittest.mock import patch
        from notification_scheduler import scheduler
        started = threading.Event()
        with patch("notification_scheduler.run_cycle", side_effect=started.set) as run:
            async with scheduler():
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
            run.assert_called_once()
            self.assertFalse(any(t.get_name() == "nestboard-notifications" for t in asyncio.all_tasks()))
