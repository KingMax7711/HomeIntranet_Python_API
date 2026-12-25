"""Tests avec plusieurs connexions dans un schéma jetable PostgreSQL local."""
import asyncio
import os
import threading
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from database import Base, engine
import push_queue as queue
from push_service import PushResult


@unittest.skipUnless(os.getenv("TEST_PUSH_QUEUE_LOCAL") == "1", "PostgreSQL de test sur demande")
class QueueTests(unittest.TestCase):
    def setUp(self):
        self.assertIn(engine.url.host, ("localhost", "127.0.0.1", "::1"))
        self.assertNotIn(os.getenv("APP_RELEASE_STATUS", "").lower(), ("prod", "production"))
        name = "test_push_" + uuid4().hex
        with engine.begin() as conn:
            self.assertIn(conn.exec_driver_sql("SELECT inet_server_addr()").scalar(), ("127.0.0.1", "::1"))
            conn.execute(CreateSchema(name))
        self.addCleanup(self.drop, name)
        self.engine = create_engine(engine.url, connect_args={"options": "-csearch_path=" + name})
        self.addCleanup(self.engine.dispose)
        self.sessions = sessionmaker(self.engine)
        with self.engine.begin() as conn:
            self.assertEqual(conn.exec_driver_sql("SELECT current_schema()").scalar(), name)
            Base.metadata.create_all(conn)
            conn.exec_driver_sql("""
                INSERT INTO houses(id) VALUES(1),(2);
                INSERT INTO users(id,house_id) VALUES(1,1),(2,1),(3,2),(4,1);
                INSERT INTO shopping_lists(id,house_id,status) VALUES(1,1,'in_progress');
                INSERT INTO notifications(house_id,actor_id,module,type,title,message,payload)
                VALUES(1,1,'shopping','shopping.started','Test','Test','{"shopping_list_id":1}');
                INSERT INTO push_subscriptions(user_id,endpoint_hash,subscription_encrypted,device_name,enabled)
                SELECT id, decode(repeat('0'||id,32),'hex'), 'fixture','Test',true FROM users;
                INSERT INTO push_preferences(user_id,type,enabled)
                SELECT id,'shopping.started',true FROM users WHERE id<>4;
            """)
        self.service = Mock()
        self.service.send.return_value = PushResult("accepted")
        enabled = patch.dict(os.environ, WEB_PUSH_ENABLED="true")
        enabled.start()
        self.addCleanup(enabled.stop)

    def drop(self, name):
        with engine.begin() as conn:
            conn.execute(DropSchema(name, cascade=True))

    def sql(self, stmt):
        with self.engine.begin() as conn:
            result = conn.exec_driver_sql(stmt)
            return result.scalar() if result.returns_rows else None

    def enqueue(self):
        with self.sessions.begin() as db:
            return queue.enqueue(db, notification_id=1, user_ids=[1, 2, 2, 3, 4], ttl=3600)

    def process(self):
        return queue.process_one(self.service, self.sessions)

    def status(self):
        return self.sql("SELECT status FROM push_deliveries")

    def test_explicit_recipients_idempotent_and_atomic(self):
        with patch.dict(os.environ, WEB_PUSH_ENABLED="false"):
            self.assertEqual(self.enqueue(), 0)
        with self.sessions() as db:
            self.assertEqual(queue.enqueue(db, notification_id=1, user_ids=[2], ttl=60), 1)
            db.rollback()
        self.assertFalse(self.process())
        self.assertEqual(self.enqueue(), 1)
        self.assertEqual(self.enqueue(), 0)
        self.assertEqual(self.sql("SELECT user_id FROM push_deliveries"), 2)
        self.assertTrue(self.process())
        self.assertEqual(self.status(), "accepted")
        self.assertFalse(self.process())
        self.service.send.assert_called_once()
        self.assertIsNone(self.service.send.call_args.kwargs["kind"])
        self.assertIsNone(self.service.send.call_args.kwargs["preview"])

    def test_event_label_only_when_allowed(self):
        self.enqueue()
        self.sql("INSERT INTO push_settings(user_id,hide_content) VALUES(2,false)")
        self.process()
        self.assertEqual(self.service.send.call_args.kwargs["kind"], "shopping.started")
        self.assertTrue(all(self.service.send.call_args.kwargs["preview"]))

    def test_house_event_to_worker_without_inbox(self):
        from notification_events import membership
        from models import Users
        self.sql("INSERT INTO push_preferences(user_id,type,enabled) VALUES(2,'house.joined',true)")
        self.sql("INSERT INTO notification_preferences(user_id,type,enabled) VALUES(2,'house.joined',false)")
        self.sql("INSERT INTO push_settings(user_id,hide_content) VALUES(2,false)")
        with self.sessions.begin() as db:
            membership(db, db.get(Users, 1), joined=True)
            self.assertFalse(self.process())  # La transaction n'est pas encore validée.
        self.assertTrue(self.process())
        self.assertEqual(self.status(), "accepted")
        self.assertEqual(self.sql("SELECT count(*) FROM notification_recipients WHERE user_id=2"), 0)
        self.service.send.assert_called_once()
        self.assertEqual(self.service.send.call_args.kwargs["user_id"], 2)
        self.assertEqual(self.service.send.call_args.kwargs["kind"], "house.joined")

    def test_concurrent_claim_and_send_outside_transaction(self):
        self.enqueue()
        with self.sessions.begin() as db:
            db.execute(text("SELECT * FROM push_deliveries FOR UPDATE"))
            self.assertFalse(self.process())
        def send(*args, **kwargs):
            self.assertEqual(self.engine.pool.checkedout(), 0)
            self.assertFalse(self.process())
            return PushResult("accepted")
        self.service.send.side_effect = send
        self.process()
        self.assertEqual(self.status(), "accepted")
        self.service.send.assert_called_once()

    def test_two_workers_drain_one_delivery(self):
        self.enqueue()
        original = queue.process_one
        sent = threading.Event()
        def transport(*args, **kwargs):
            sent.set()
            return PushResult("accepted")
        self.service.send.side_effect = transport

        async def run():
            with patch.object(queue.PushService, "from_env", return_value=self.service), \
                    patch.object(queue, "process_one", side_effect=lambda service: original(service, self.sessions)):
                async with queue.push_worker(), queue.push_worker():
                    self.assertTrue(await asyncio.to_thread(sent.wait, 3))

        asyncio.run(run())
        self.assertEqual(self.status(), "accepted")
        self.service.send.assert_called_once()

    def test_abandoned_claim_and_stale_result(self):
        self.enqueue()
        with self.sessions.begin() as db:
            first = queue._claim(db)
        self.assertFalse(self.process())
        self.sql("UPDATE push_deliveries SET lease_until=now()-interval '1 second'")
        self.process()
        with self.sessions.begin() as db:
            queue._finish(db, first, PushResult("gone"))
        self.assertEqual(self.status(), "accepted")
        self.assertEqual(self.sql("SELECT attempts FROM push_deliveries"), 2)
        self.assertTrue(self.sql("SELECT enabled FROM push_subscriptions WHERE user_id=2"))

    def test_retry_after_and_limit(self):
        self.enqueue()
        self.service.send.return_value = PushResult("retry", "HTTP_429", 75)
        self.process()
        self.assertTrue(self.sql("SELECT next_attempt_at-created_at >= interval '75 seconds' FROM push_deliveries"))
        self.assertFalse(self.process())
        for _ in range(queue.MAX_ATTEMPTS - 1):
            self.sql("UPDATE push_deliveries SET next_attempt_at=now()")
            self.process()
        self.assertEqual(self.status(), "failed")
        self.assertEqual(self.service.send.call_count, queue.MAX_ATTEMPTS)

    def test_no_retry_after_deadline(self):
        self.enqueue()
        self.service.send.return_value = PushResult("retry", "HTTP_429", 7200)
        self.process()
        self.assertEqual(self.status(), "expired")

    def test_gone_revokes_only_target_device(self):
        self.enqueue()
        self.service.send.return_value = PushResult("gone", "HTTP_410")
        self.process()
        self.assertEqual(self.status(), "failed")
        self.assertEqual(self.sql("SELECT user_id FROM push_subscriptions WHERE NOT enabled"), 2)
        self.assertEqual(self.sql("SELECT count(*) FROM push_subscriptions WHERE enabled"), 3)

    def test_expired_before_reservation(self):
        self.enqueue()
        self.sql("""UPDATE push_deliveries SET created_at=now()-interval '2 hours',
                  expires_at=now()-interval '1 hour'""")
        self.process()
        self.assertEqual(self.status(), "expired")
        self.service.send.assert_not_called()

    def test_multiple_devices_and_transport_exception(self):
        self.sql("""INSERT INTO push_subscriptions(user_id,endpoint_hash,subscription_encrypted,device_name,enabled)
                  VALUES(2,decode(repeat('ff',32),'hex'),'fixture','Second',true)""")
        self.assertEqual(self.enqueue(), 2)
        self.service.send.side_effect = [RuntimeError("secret"), PushResult("accepted")]
        with patch.object(queue, "api_log") as log:
            self.process()
            self.assertNotIn("secret", str(log.call_args))
        self.process()
        self.assertEqual(self.sql("SELECT count(*) FROM push_deliveries WHERE status='pending'"), 1)
        self.assertEqual(self.sql("SELECT count(*) FROM push_deliveries WHERE status='accepted'"), 1)

    def test_late_gone_does_not_revoke_renewed_subscription(self):
        self.enqueue()
        with self.sessions.begin() as db:
            claim = queue._claim(db)
        self.sql("UPDATE push_subscriptions SET last_seen_at=last_seen_at+interval '1 minute'")
        with self.sessions.begin() as db:
            queue._finish(db, claim, PushResult("gone"))
        self.assertTrue(self.sql("SELECT enabled FROM push_subscriptions WHERE user_id=2"))

    def test_recheck_before_send(self):
        for change in (
            "UPDATE shopping_lists SET status='completed' WHERE id=1",
            "UPDATE users SET house_id=2 WHERE id=2",
            "UPDATE push_subscriptions SET enabled=false WHERE user_id=2",
            "UPDATE push_preferences SET enabled=false WHERE user_id=2",
            "INSERT INTO notification_recipients(notification_id,user_id,read_at) VALUES(1,2,now())",
            "INSERT INTO notification_recipients(notification_id,user_id,dismissed_at) VALUES(1,2,now())",
            """INSERT INTO push_settings(user_id,quiet_enabled,quiet_start,quiet_end)
               SELECT 2,true,(localtime_at_paris-interval '5 minutes')::time,
                   (localtime_at_paris+interval '5 minutes')::time
               FROM (SELECT timezone('Europe/Paris',now()) AS localtime_at_paris) a""",
        ):
            with self.subTest(change=change), self.engine.connect() as conn:
                with conn.begin() as transaction:
                    sessions = sessionmaker(conn, join_transaction_mode="create_savepoint")
                    with sessions.begin() as db:
                        self.assertEqual(queue.enqueue(db, notification_id=1, user_ids=[2], ttl=60), 1)
                    conn.exec_driver_sql(change)
                    queue.process_one(self.service, sessions)
                    self.assertEqual(conn.exec_driver_sql("SELECT status FROM push_deliveries").scalar(), "cancelled")
                    transaction.rollback()
        self.service.send.assert_not_called()


class PushWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_fastapi_lifespan(self):
        with patch.dict(os.environ, DB_BOOTSTRAP="false"):
            import main
        started = threading.Event()
        with patch.object(main, "create_default_admin_user"), patch.object(main, "api_log"), \
                patch("notification_scheduler.run_cycle"), patch.object(queue.PushService, "from_env", return_value=Mock()), \
                patch.object(queue, "process_one", side_effect=lambda _: started.set()):
            async with main.app.router.lifespan_context(main.app):
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
                tasks = {task.get_name() for task in asyncio.all_tasks()}
                self.assertTrue({"nestboard-push", "nestboard-notifications"} <= tasks)
            self.assertFalse(any(t.get_name().startswith("nestboard-") for t in asyncio.all_tasks()))

    async def test_worker_stops_during_wait(self):
        started = threading.Event()
        with patch.object(queue.PushService, "from_env", return_value=Mock()), \
                patch.object(queue, "process_one", side_effect=lambda _: started.set()):
            async with queue.push_worker():
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
            self.assertFalse(any(t.get_name() == "nestboard-push" for t in asyncio.all_tasks()))

    async def test_invalid_configuration_can_stop_without_sending(self):
        started = threading.Event()

        def invalid():
            started.set()
            raise ValueError("private fixture")

        with patch.object(queue.PushService, "from_env", side_effect=invalid), \
                patch.object(queue, "process_one") as run, patch.object(queue, "api_log") as log:
            async with queue.push_worker():
                self.assertTrue(await asyncio.to_thread(started.wait, 2))
            run.assert_not_called()
            log.assert_called_once()
            self.assertNotIn("private fixture", str(log.call_args))

    async def test_disabled_never_polls(self):
        with patch.dict(os.environ, WEB_PUSH_ENABLED="false"), patch.object(queue, "process_one") as run:
            async with queue.push_worker():
                await asyncio.sleep(0.02)
            run.assert_not_called()
