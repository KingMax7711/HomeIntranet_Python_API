from types import SimpleNamespace
from unittest import TestCase

from fridge.fridge_movements import can_reverse


class UndoTests(TestCase):
    def setUp(self):
        self.user = SimpleNamespace(id=1, house_id=2)
        self.event = SimpleNamespace(action="consume", user_id=1, house_id=2,
                                     new_state={"version": 4})

    def test_latest_consumption_only(self):
        self.assertTrue(can_reverse(self.event, self.user, 4, None))
        self.assertFalse(can_reverse(self.event, self.user, 5, None))
        self.assertFalse(can_reverse(self.event, self.user, None, None))
        self.assertFalse(can_reverse(self.event, self.user, 4, 17))

    def test_other_member_or_house(self):
        for member in [SimpleNamespace(id=2, house_id=2), SimpleNamespace(id=1, house_id=3)]:
            self.assertFalse(can_reverse(self.event, member, 4, None))

    def test_other_actions(self):
        for action in ("add", "delete", "import", "state_change", "undo"):
            self.event.action = action
            self.assertFalse(can_reverse(self.event, self.user, 4, None))
