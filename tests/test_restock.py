from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from pydantic import ValidationError

from fridge.restock import Restock, Suggestion, should_suggest, add_to_shopping
from fridge.fridge_movements import can_reverse


class RestockTests(TestCase):
    def test_household_defaults(self):
        self.assertFalse(should_suggest(1, None))
        self.assertTrue(should_suggest(0, None))

    def test_threshold_and_opt_out(self):
        pref = SimpleNamespace(suggest_restock=True, minimum_quantity=2)
        self.assertTrue(should_suggest(2, pref))
        self.assertFalse(should_suggest(3, pref))
        pref.suggest_restock = False
        self.assertFalse(should_suggest(0, pref))

    @patch("fridge.restock.active_list", return_value=None)
    def test_low_container_is_excluded_only_from_reserves(self, _active):
        from fridge.restock import suggestion
        db = MagicMock()
        stock = db.query.return_value.join.return_value.filter.return_value
        prefs = db.query.return_value.filter_by.return_value
        prefs.first.return_value = None
        stock.scalar.return_value = 1
        self.assertIsNone(suggestion(db, 2, 1))
        self.assertEqual(suggestion(db, 2, 1, almost_empty=True).remaining, 0)
        stock.scalar.return_value = 2
        self.assertIsNone(suggestion(db, 2, 1, almost_empty=True))
        pref = SimpleNamespace(suggest_restock=True, minimum_quantity=1, units_per_package=1)
        prefs.first.return_value = pref
        self.assertEqual(suggestion(db, 2, 1, almost_empty=True).remaining, 1)
        pref.suggest_restock = False
        self.assertIsNone(suggestion(db, 2, 1, almost_empty=True))

    def test_discard_is_reversible(self):
        user = SimpleNamespace(id=1, house_id=2)
        event = SimpleNamespace(action="discard", user_id=1, house_id=2, new_state={"version": 3})
        self.assertTrue(can_reverse(event, user, 3, None))

    def test_invalid_pack_count(self):
        for quantity in [0, -1, 0.5, True]:
            with self.assertRaises(ValidationError):
                Restock(movement_id=1, list_id=None, quantity=quantity)

    def simulate(self, status, list_id):
        db = MagicMock()
        db.query.return_value.filter_by.return_value.first.return_value = None
        user = SimpleNamespace(id=1, house_id=2)
        request = Restock(movement_id=1, list_id=7, quantity=1)
        offer = Suggestion(status=status, list_id=list_id, remaining=0, units_per_package=12)
        with patch("fridge.restock.suggestion", return_value=offer):
            result = add_to_shopping(db, user, request)
        db.add.assert_not_called()
        return result

    def test_no_duplicates(self):
        self.assertFalse(self.simulate("existing", 7)["added"])

    def test_no_silent_change_of_list(self):
        for status, key in [("create", None), ("preparation", 9)]:
            with self.assertRaises(HTTPException) as exc:
                self.simulate(status, key)
            self.assertEqual(exc.exception.status_code, 409)
