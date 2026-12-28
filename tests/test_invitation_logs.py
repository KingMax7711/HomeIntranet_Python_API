import json
import logging
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from log import JSONFormatter, _safe_access_path, api_log


class InvitationLogTests(unittest.TestCase):
    def test_uvicorn_masks_old_path_and_drops_query(self):
        for status in (200, 404, 401):
            for path in ("/api/houses/join/Example42", "/houses/join/Example42",
                         "/api/houses/join%2FExample42", "/api/houses/join?code=Example42"):
                record = logging.LogRecord("uvicorn.access", logging.INFO, "", 1,
                                           '%s - "%s %s HTTP/%s" %d',
                                           ("local", "POST", path, "1.1", status), None)
                self.assertTrue(_safe_access_path(record))
                self.assertNotIn("Example42", record.getMessage())
                self.assertIn(str(status), record.getMessage())

    def test_application_logs_keep_only_template_and_id(self):
        request = SimpleNamespace(
            scope={"route": SimpleNamespace(path="/houses/join/{invitation_code}")},
            url=SimpleNamespace(path="/houses/join/Example42"), method="POST",
        )
        with patch("log._ensure_logger") as logger:
            api_log("join", user_id=42, request=request, redact_keys=["custom"],
                    data={"form": [{"invitation_code": "Example42", "Email": "demo@example.invalid"}]})
        args, kwargs = logger.return_value.log.call_args
        record = logging.makeLogRecord({"msg": args[1], **kwargs["extra"]})
        line = JSONFormatter().format(record)
        self.assertNotIn("Example42", line)
        self.assertNotIn("demo@example.invalid", line)
        self.assertEqual(json.loads(line)["user"], {"id": 42})
        self.assertEqual(json.loads(line)["request"]["path"], "/houses/join/{invitation_code}")
