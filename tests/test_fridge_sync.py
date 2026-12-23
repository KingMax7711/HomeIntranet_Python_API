from datetime import date
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock

from fastapi import HTTPException

from fridge.fridge_items_view import inventory_response, inventory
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
