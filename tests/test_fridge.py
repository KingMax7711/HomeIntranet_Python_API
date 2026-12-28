"""Regression tests using mocked sessions only. No application startup."""
from datetime import date
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from pydantic import ValidationError

from fridge import fridge_items as items
from fridge import fridge_preferences as prefs
from fridge.lots import change_state, consume, active_lot
from fridge.fridge_items_view import first_lots
from models import FridgeItem


class FridgeTests(IsolatedAsyncioTestCase):
    async def test_delete_occupied_fridge_preserves_all_lots(self):
        from fridge.fridges import delete_fridge
        db = MagicMock()
        query = db.query.return_value.filter.return_value.with_for_update.return_value
        query.all.return_value = [SimpleNamespace(archived_at=date.today()), SimpleNamespace(archived_at=None)]
        with self.assertRaises(HTTPException) as error:
            await delete_fridge(1, db, SimpleNamespace(house_id=1))
        self.assertEqual(error.exception.status_code, 409)
        db.delete.assert_not_called()
        db.commit.assert_not_called()

    async def test_empty_fridge_with_archived_lot(self):
        from fridge.fridges import delete_fridge
        db = MagicMock()
        query = db.query.return_value.filter.return_value.with_for_update.return_value
        archived = SimpleNamespace(archived_at=date.today())
        query.all.return_value = [archived]
        await delete_fridge(1, db, SimpleNamespace(house_id=1))
        db.delete.assert_any_call(archived)
        db.delete.assert_any_call(query.first.return_value)
        db.commit.assert_called_once()

    def test_fridge_name_cannot_be_blank(self):
        from fridge.fridges import FridgeCreate
        with self.assertRaises(ValidationError):
            FridgeCreate(name="  ")

    def setUp(self):
        self.db = MagicMock()
        self.user = SimpleNamespace(house_id=1, id=1)
        self.fridge = SimpleNamespace(id=2, house_id=1)
        self.entry = items.FridgeItemCreate(product=5, fridge_id=2)

    def test_invalid_quantity(self):
        for quantity in (-1, 0):
            with self.assertRaises(ValidationError):
                items.FridgeItemCreate(product=5, fridge_id=2, quantity=quantity)
            with self.assertRaises(ValidationError):
                items.FridgeItemUpdate(quantity=quantity)

    async def test_optional_fields(self):
        lot = FridgeItem(id=1, product_id=5, fridge_id=2, quantity=1, version=1, tracking_mode="unit", consumption_state=None, comment="keep", expiration_date=date(2027, 1, 1))
        self.db.query.return_value.join.return_value.filter.return_value.with_for_update.return_value.first.return_value = lot
        await items.update_fridge_item(1, items.FridgeItemUpdate(quantity=4), self.db, self.user)
        self.assertEqual((lot.comment, lot.expiration_date), ("keep", date(2027, 1, 1)))
        clear = items.FridgeItemUpdate(comment=None, expiration_date=None)
        await items.update_fridge_item(1, clear, self.db, self.user)
        self.assertIsNone(lot.comment)
        self.assertIsNone(lot.expiration_date)

    async def test_unknown_origin(self):
        self.db.query.return_value.join.return_value.filter.return_value.with_for_update.return_value.first.return_value = None
        with self.assertRaises(HTTPException) as error:
            await items.move_fridge_item(1, 2, self.db, self.user)
        self.assertEqual(error.exception.status_code, 404)
        self.db.commit.assert_not_called()

    async def test_batch_rollback(self):
        self.db.query.return_value.filter.return_value.all.return_value = [self.fridge]
        with patch.object(items, "_resolve_or_create_product_id", side_effect=[5, HTTPException(404)]):
            with self.assertRaises(HTTPException):
                await items.massive_create_fridge_items([self.entry]*2, self.db, self.user)
        self.db.add.assert_called_once()
        self.db.commit.assert_not_called()
        self.db.rollback.assert_called_once()

    async def test_one_commit_per_batch(self):
        self.db.query.return_value.filter.return_value.all.return_value = [self.fridge]
        self.db.query.return_value.filter_by.return_value.first.return_value = None
        def add(entry):
            entry.id = self.db.add.call_count
            entry.version = 1
        self.db.add.side_effect = add
        with patch.object(items, "_resolve_or_create_product_id", return_value=5):
            result = await items.massive_create_fridge_items([self.entry]*2, self.db, self.user)
        self.assertEqual([entry.id for entry in result], [1, 2])
        self.db.commit.assert_called_once()

    def test_invalid_preference(self):
        for value in (dict(units_per_package=0), dict(tracking_mode="other"), dict(house_id=7)):
            with self.assertRaises(ValidationError):
                prefs.Preference(**value)

    def test_preference_scope(self):
        self.db.query.return_value.filter_by.return_value.first.side_effect = [object(), None]
        with self.assertRaises(HTTPException):
            prefs.save_preferences(5, prefs.Preference(default_fridge_id=9), self.db, self.user)
        self.db.query.return_value.filter_by.assert_any_call(id=5, house_id=1)
        self.db.query.return_value.filter_by.assert_any_call(id=9, house_id=1)
        self.db.commit.assert_not_called()

    def test_preference_upsert(self):
        data = prefs.Preference(units_per_package=12)
        self.assertEqual(prefs.save_preferences(5, data, self.db, self.user), data)
        sql = str(self.db.execute.call_args.args[0])
        self.assertIn("ON CONFLICT ON CONSTRAINT uq_fridge_preference_house_product", sql)
        self.db.commit.assert_called_once()


    def test_split_one_container_preserves_metadata(self):
        lot = FridgeItem(product_id=5, fridge_id=2, quantity=3, tracking_mode="visual",
                         consumption_state="full", comment="keep", expiration_date=date(2027, 1, 1))
        opened = change_state(self.db, lot, "opened")
        self.assertEqual((lot.quantity, lot.consumption_state), (2, "full"))
        self.assertEqual((opened.quantity, opened.consumption_state), (1, "opened"))
        self.assertEqual((opened.comment, opened.expiration_date), ("keep", lot.expiration_date))
        self.assertIs(change_state(self.db, opened, "low"), opened)
        self.db.add.assert_called_once_with(opened)
        consume(opened, 1)
        self.assertEqual(opened.quantity, 0)
        self.assertIsNotNone(opened.archived_at)

    def test_consumption_guards(self):
        lot = FridgeItem(quantity=2, tracking_mode="unit")
        with self.assertRaises(HTTPException):
            change_state(self.db, lot, "opened")
        for amount in (0, -1, 3):
            with self.assertRaises(HTTPException):
                consume(lot, amount)
        consume(lot, 1)
        self.assertEqual(lot.quantity, 1)
        self.assertIsNone(lot.archived_at)

    def test_visual_consumption_one_at_a_time(self):
        lot = FridgeItem(quantity=3, tracking_mode="visual", consumption_state="full")
        with self.assertRaises(HTTPException):
            consume(lot, 2)
        self.assertIs(change_state(self.db, lot, "full"), lot)
        self.db.add.assert_not_called()

    def test_stale_version(self):
        query = self.db.query.return_value.join.return_value.filter.return_value
        query.with_for_update.return_value.first.return_value = FridgeItem(version=3)
        with self.assertRaises(HTTPException) as error:
            active_lot(self.db, 1, 2, 2)
        self.assertEqual(error.exception.status_code, 409)

    def test_earliest_eligible_lot(self):
        today = date(2027, 1, 5)
        stock = [FridgeItem(id=i, product_id=5, tracking_mode="unit", expiration_date=d)
                 for i, d in enumerate([None, date(2027, 1, 4), date(2027, 1, 9), today])]
        self.assertEqual(first_lots(stock, today), {3})
        self.assertEqual(first_lots(stock[:2], today), {0})
        self.assertEqual(first_lots(stock[1:2], today), set())


class ManualDefaultsTests(TestCase):
    def test_manual_quantity_is_not_package_size(self):
        db = MagicMock()
        query = db.query.return_value.filter.return_value.order_by.return_value
        pref = prefs.Preference(default_fridge_id=3, tracking_mode="unit", units_per_package=12)
        with patch("fridge.fridge_preferences.read_preferences", return_value=pref):
            query.first.return_value = ({"quantity": 6},)
            defaults = prefs.manual_defaults(1, db, SimpleNamespace(house_id=1))
            self.assertEqual(defaults.quantity, 6)
            self.assertEqual(defaults.units_per_package, 12)
            query.first.return_value = None
            self.assertEqual(prefs.manual_defaults(1, db, SimpleNamespace(house_id=1)).quantity, 12)
