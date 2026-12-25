from datetime import date
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import HTTPException, Response

from fridge.fridge_items_view import inventory_response, inventory, home_summary
from fridge.lots import active_lot


class SyncTests(TestCase):
    def setUp(self):
        self.payload = {"house_id": 1, "fridges": [{"items": [{"expiration_date": date(2027, 1, 1)}]}],
                        "pending": []}
        self.tag = inventory_response(self.payload, None).headers["etag"]

    def test_not_modified(self):
        for value in (self.tag, "W/" + self.tag, '"old", ' + self.tag):
            response = inventory_response(self.payload, value)
            self.assertEqual(response.status_code, 304)
            self.assertEqual(response.body, b"")
            self.assertEqual(response.headers["etag"], self.tag)

    def test_house_and_pending_are_part_of_validator(self):
        for change in ({"house_id": 2}, {"pending": [{"id": 8}]}, {"fridges": []}):
            response = inventory_response({**self.payload, **change}, self.tag)
            self.assertEqual(response.status_code, 200)
            self.assertNotEqual(response.headers["etag"], self.tag)
            self.assertIn("private", response.headers["cache-control"])

    def test_no_house_returns_no_stock(self):
        db = MagicMock()
        self.assertEqual(inventory(db, SimpleNamespace(house_id=None))["fridges"], [])
        db.query.assert_not_called()

    def test_conflict_after_remote_update(self):
        db = MagicMock()
        row = db.query.return_value.join.return_value.filter.return_value
        row.with_for_update.return_value.first.return_value = SimpleNamespace(version=3)
        with self.assertRaises(HTTPException) as error:
            active_lot(db, 1, 7, 2)
        self.assertEqual(error.exception.status_code, 409)

    def test_summary_without_house_never_queries_stock(self):
        db = MagicMock()
        response = Response()
        result = home_summary(response, SimpleNamespace(house_id=None), db)
        self.assertEqual(result.products, 0)
        self.assertEqual(response.headers["cache-control"], "private, no-store")
        db.query.assert_not_called()

    @patch("fridge.fridge_items_view.pending")
    def test_summary_counts_only_suggested_lists(self, pending):
        from sqlalchemy import create_engine
        from sqlalchemy.orm import Session

        user = SimpleNamespace(house_id=3)
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        db = Session(engine)
        self.addCleanup(db.close)
        db.connection = MagicMock()
        with engine.begin() as conn:
            conn.exec_driver_sql("CREATE TABLE products (id INTEGER, name TEXT, house_id INTEGER)")
            conn.exec_driver_sql("INSERT INTO products VALUES (1,'Lait',3),(2,'Yaourt',3),(3,'Beurre',3)")
            conn.exec_driver_sql("CREATE TABLE fridges (id INTEGER, house_id INTEGER)")
            conn.exec_driver_sql("CREATE TABLE fridge_items (fridge_id INTEGER, product_id INTEGER, "
                                 "tracking_mode TEXT, expiration_date DATE, archived_at TEXT)")
            conn.exec_driver_sql("INSERT INTO fridges VALUES (1,3),(2,3),(3,4)")
            conn.exec_driver_sql("""INSERT INTO fridge_items VALUES
                (1,1,'unit','2026-12-22',NULL),(1,1,'unit','2026-12-24',NULL),
                (1,2,'unit','2026-12-26',NULL),(1,2,'visual','2026-12-23',NULL),
                (1,3,'unit',NULL,NULL),(1,3,'unit','2026-12-20','archived'),
                (3,1,'unit','2026-12-20',NULL)""")
        pending.return_value = [{"suggest": True}, {"suggest": False}]
        result = home_summary(Response(), user, db, date(2026, 12, 23))
        pending.assert_called_once_with(db, user)
        self.assertEqual(result.model_dump(), dict(house_id=3, fridges=2, products=4,
                                                  soon=2, expired=1, pending_lists=1,
                                                  soon_names=("Yaourt",), expired_names=("Lait",)))
