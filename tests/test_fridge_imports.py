from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from pydantic import ValidationError

from fridge import fridge_imports as imports
from models import FridgeImport, FridgeItem


class ImportTests(TestCase):
    def setUp(self):
        self.db = MagicMock()
        self.user = SimpleNamespace(id=1, house_id=2)
        self.article = SimpleNamespace(id=10, quantity=2)
        self.product = SimpleNamespace(id=20)
        self.rows = [(self.article, self.product, None)]
        self.entry = imports.Decision(shopping_list_item_id=10, action="import",
                                      fridge_id=3, units_per_package=12)
        self.db.query.return_value.filter.return_value.all.return_value = [SimpleNamespace(id=3)]

    def confirm(self, *items):
        with patch.object(imports, "completed_list"), patch.object(imports, "eligible") as query:
            filtered = query.return_value.filter.return_value.order_by.return_value
            filtered.with_for_update.return_value.all.return_value = self.rows
            data = imports.Batch(shopping_list_id=4, items=list(items))
            return imports.confirm(data, self.db, self.user)

    def test_quantity_is_derived_from_purchase(self):
        self.confirm(self.entry)
        record, lot, movement = [call.args[0] for call in self.db.add.call_args_list]
        self.assertEqual((movement.action, movement.quantity_delta), ("import", 24))
        self.assertIsInstance(record, FridgeImport)
        self.assertIsInstance(lot, FridgeItem)
        self.assertEqual((record.purchased_quantity, lot.quantity), (2, 24))
        self.db.commit.assert_called_once()

    def test_missing_or_processed_line_is_a_conflict(self):
        self.rows = []
        with self.assertRaises(HTTPException) as error:
            self.confirm(self.entry)
        self.assertEqual(error.exception.status_code, 409)
        self.db.rollback.assert_called_once()
        self.db.commit.assert_not_called()

    def test_duplicate_in_batch(self):
        with self.assertRaises(HTTPException):
            self.confirm(self.entry, self.entry)
        self.db.add.assert_not_called()

    def test_foreign_destination(self):
        self.db.query.return_value.filter.return_value.all.return_value = []
        with self.assertRaises(HTTPException):
            self.confirm(self.entry)
        self.db.add.assert_not_called()

    def test_ignored_item_creates_no_lot(self):
        self.db.query.return_value.filter.return_value.all.return_value = []
        self.confirm(imports.Decision(shopping_list_item_id=10, action="ignore"))
        self.db.add.assert_called_once()
        self.assertEqual(self.db.add.call_args.args[0].status, "ignored")

    def test_client_cannot_supply_stock_quantity(self):
        with self.assertRaises(ValidationError):
            imports.Decision(shopping_list_item_id=10, action="import", quantity=25)
