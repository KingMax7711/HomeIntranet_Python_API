"""Vérifications de démarrage sans accès à PostgreSQL ni aux services push."""
from contextlib import nullcontext
import os
import secrets
import subprocess
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from startup_config import StartupConfigurationError, require_setting


class ConfigurationTests(unittest.TestCase):
    def test_missing_empty_and_whitespace_only(self):
        for name in ("SECRET_KEY", "DEFAULT_ADMIN_PASSWORD"):
            for value in (None, "", " \t\n"):
                with self.subTest(name=name, absent=value is None):
                    with patch.dict(os.environ):
                        os.environ.pop(name, None)
                        if value is not None:
                            os.environ[name] = value
                        with self.assertRaises(StartupConfigurationError) as error:
                            require_setting(name)
                        self.assertEqual(str(error.exception), f"{name} est absente ou vide.")

    def test_direct_import_without_key_fails_before_database_bootstrap(self):
        # Un interpréteur neuf contourne le cache d'importation du processus de test.
        script = """
import os
from unittest.mock import patch
from startup_config import StartupConfigurationError
with patch('dotenv.load_dotenv', return_value=False):
    os.environ.pop('SECRET_KEY', None)
    os.environ.update(POSTGRES_HOST='127.0.0.1', POSTGRES_PORT='5432', DB_BOOTSTRAP='false')
    try:
        import auth
    except StartupConfigurationError as exc:
        if 'SECRET_KEY' in str(exc):
            raise SystemExit(0)
    raise SystemExit(1)
"""
        result = subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parents[1],
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0)

    def test_existing_values_are_not_trimmed(self):
        for name in ("SECRET_KEY", "DEFAULT_ADMIN_PASSWORD"):
            value = " " + secrets.token_urlsafe() + " "
            with patch.dict(os.environ, {name: value}):
                self.assertTrue(require_setting(name) == value)


class StartupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        with patch.dict(os.environ, DB_BOOTSTRAP="false"):
            import main
        self.main = main
        self.db = Mock()
        self.enterContext(patch.object(main, "SessionLocal", return_value=self.db))
        self.enterContext(patch.object(main, "api_log"))
        self.scheduler = self.enterContext(patch.object(main, "scheduler", return_value=nullcontext()))
        self.worker = self.enterContext(patch.object(main, "push_worker", return_value=nullcontext()))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("DEFAULT_ADMIN_PASSWORD", None)

    async def test_empty_database_requires_password_before_tasks(self):
        self.db.query.return_value.count.return_value = 0
        for value in (None, "", " \t"):
            with self.subTest(absent=value is None):
                if value is not None:
                    os.environ["DEFAULT_ADMIN_PASSWORD"] = value
                with self.assertRaisesRegex(StartupConfigurationError, "DEFAULT_ADMIN_PASSWORD"):
                    async with self.main.app.router.lifespan_context(self.main.app):
                        self.fail("Le serveur ne doit pas démarrer.")
                self.db.close.assert_called()
        self.db.add.assert_not_called()
        self.db.commit.assert_not_called()
        self.scheduler.assert_not_called()
        self.worker.assert_not_called()

    async def test_existing_users_need_no_bootstrap_password(self):
        self.db.query.return_value.count.return_value = 1
        async with self.main.app.router.lifespan_context(self.main.app):
            self.scheduler.assert_called_once()
            self.worker.assert_called_once()
        self.db.add.assert_not_called()
        self.db.commit.assert_not_called()
        self.db.close.assert_called_once()

    async def test_initial_owner_uses_configured_password(self):
        self.db.query.return_value.count.return_value = 0
        password = " " + secrets.token_urlsafe() + " "
        os.environ["DEFAULT_ADMIN_PASSWORD"] = password
        with patch.object(self.main.auth, "add_new_user") as add:
            async with self.main.app.router.lifespan_context(self.main.app):
                add.assert_called_once()
                owner = add.call_args.args[1]
                self.assertEqual(owner.privileges, "owner")
                self.assertTrue(self.main.bcrypt_context.verify(password, owner.password))
                self.db.commit.assert_called_once()
        self.db.close.assert_called_once()
