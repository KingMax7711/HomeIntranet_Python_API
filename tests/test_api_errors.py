"""Contrat d’erreur HTTP, sans démarrage des workers ni connexion à la base."""
import unittest
from unittest.mock import patch

from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field

from api_errors import install_error_handlers


class Form(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = Field(min_length=8)
    quantity: int


class ErrorTests(unittest.TestCase):
    def setUp(self):
        app = FastAPI()
        install_error_handlers(app)

        @app.post("/form")
        def submit(form: Form):
            return {"ok": True}

        @app.get("/status/{status}")
        def fail(status: int):
            if status == 500:
                raise RuntimeError("private_input")
            detail = {400: "New password must be different from current password",
                      401: "Identifiants invalides", 409: "Stock modified. Refresh the fridge.",
                      429: "Attends 30 secondes avant un autre test"}.get(status, "private_input")
            headers = {401: {"WWW-Authenticate": "Bearer"}, 429: {"Retry-After": "30"},
                       304: {"ETag": '"abc"', "Cache-Control": "private, no-cache"}}
            raise HTTPException(status, detail, headers=headers.get(status))

        self.client = TestClient(app)
        self.addCleanup(self.client.close)

    def test_success_and_sync_unchanged(self):
        self.assertEqual(self.client.post("/form", json={"password": "abcdefgh", "quantity": 2}).json(), {"ok": True})
        r = self.client.get("/status/304")
        self.assertEqual((r.status_code, r.content, r.headers["etag"]), (304, b"", '"abc"'))
        self.assertEqual(r.headers["cache-control"], "private, no-cache")

    def test_business_errors_keep_status_headers_and_string_detail(self):
        for status, code in [(400, "password_unchanged"), (401, "invalid_credentials"),
                             (409, "stock_changed"), (429, "push_rate_limit")]:
            with self.subTest(status=status):
                r = self.client.get(f"/status/{status}")
                self.assertEqual((r.status_code, r.json()["code"]), (status, code))
                self.assertEqual(r.json()["detail"], r.json()["message"])
                self.assertIn("no-store", r.headers["cache-control"])
                if status == 401:
                    self.assertEqual(r.headers["www-authenticate"], "Bearer")
                if status == 429:
                    self.assertEqual(r.headers["retry-after"], "30")

    def test_validation_never_echoes_values_or_arbitrary_keys(self):
        r = self.client.post("/form", json={"password": "secret", "private_input": "token"})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.json()["code"], "validation_error")
        issues = r.json()["detail"]
        self.assertEqual(issues[0]["loc"], ["body", "password"])
        self.assertEqual(issues[1]["msg"], "Quantité — Champ obligatoire.")
        for text in ("secret", "private_input", "token", '"input"', '"ctx"'):
            self.assertNotIn(text, r.text)

    def test_unknown_http_errors_are_private(self):
        for status in (400, 503):
            self.assertNotIn("private_input", self.client.get(f"/status/{status}").text)
        self.assertEqual(self.client.get("/unknown").json()["code"], "not_found")
        self.assertIn("POST", self.client.get("/form").headers["allow"])

    @patch("api_errors.api_log")
    def test_unexpected_error_is_correlated_without_private_data(self, log):
        r = self.client.get("/status/500?password=secret")
        self.assertEqual((r.status_code, r.json()["code"]), (500, "server_error"))
        self.assertEqual(log.call_args.kwargs["correlation_id"], r.json()["reference"])
        for text in ("private_input", "secret"):
            self.assertNotIn(text, str(log.call_args) + r.text)
