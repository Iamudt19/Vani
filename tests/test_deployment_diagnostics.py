"""Offline regressions for public information routing and config checks."""

import importlib.util
import sys
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server" / "voice"))
import care
import front_call
import storage

spec = importlib.util.spec_from_file_location("config_check", ROOT / "scripts" / "check_deployment_config.py")
config_check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(config_check)


class FakeConnection:
    def select(self, table, columns=None, **kwargs):
        if table == "hospital":
            return [("Hospital", "Test Hospital"), ("Location", "Test City")]
        raise AssertionError(f"Unexpected table: {table}")


class PublicInformationTests(unittest.TestCase):
    def test_nested_information_answer_reuses_outer_connection(self):
        openings = []

        @contextmanager
        def open_connection(*, readonly=False, guards=None):
            self.assertTrue(readonly)
            openings.append(1)
            yield FakeConnection()

        with patch.object(care, "connect", open_connection), patch.object(care.storage, "backend", return_value="mongodb"):
            result = front_call.answer("", "your name")
        self.assertIn("Test Hospital", result["reply"])
        self.assertEqual(len(openings), 1)

    def test_standalone_information_still_opens_connection(self):
        @contextmanager
        def open_connection(*, readonly=False, guards=None):
            self.assertTrue(readonly)
            yield FakeConnection()

        with patch.object(care, "connect", open_connection), patch.object(care.storage, "backend", return_value="mongodb"):
            self.assertIn("Test Hospital", care.answer("hello", readonly=True)["reply"])


class ConfigCheckTests(unittest.TestCase):
    def test_missing_and_invalid_values_do_not_leak_secrets(self):
        errors, warnings = config_check.check_config(
            {"VANI_STORAGE": "sqlite", "MONGODB_URI": "https://secret.example", "MONGODB_DATABASE": "vani"},
            ["payments"],
        )
        self.assertTrue(errors)
        self.assertNotIn("secret.example", str(errors + warnings))

    def test_valid_atlas_format_and_optional_features(self):
        errors, warnings = config_check.check_config(
            {"VANI_STORAGE": "mongodb", "MONGODB_URI": "mongodb+srv://example.invalid/", "MONGODB_DATABASE": "vani"},
            [],
        )
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])

    def test_booking_diagnostics_identify_disabled_workflow_and_missing_otp(self):
        errors,_ = config_check.check_config({
            'VANI_STORAGE':'mongodb','MONGODB_URI':'mongodb+srv://example.invalid/',
            'MONGODB_DATABASE':'vani','VANI_PUBLIC_WORKFLOW':'directory',
            'VANI_SESSION_SECRET':'short','TWILIO_ACCOUNT_SID':'fixture','TWILIO_AUTH_TOKEN':'fixture'},['booking'])
        self.assertTrue(any('VANI_PUBLIC_WORKFLOW' in item for item in errors))
        self.assertTrue(any('VANI_SESSION_SECRET' in item for item in errors))
        self.assertTrue(any('OTP delivery' in item for item in errors))

    def test_booking_accepts_verify_without_a_plain_sms_sender(self):
        errors,_ = config_check.check_config({
            'VANI_STORAGE':'mongodb','MONGODB_URI':'mongodb+srv://example.invalid/',
            'MONGODB_DATABASE':'vani','VANI_PUBLIC_WORKFLOW':'booking',
            'VANI_SESSION_SECRET':'a' * 32,'TWILIO_ACCOUNT_SID':'fixture',
            'TWILIO_AUTH_TOKEN':'fixture','TWILIO_VERIFY_SERVICE_SID':'fixture'},['booking'])
        self.assertEqual(errors,[])

    def test_render_email_requires_oauth_instead_of_smtp_password(self):
        values={'VANI_STORAGE':'mongodb','MONGODB_URI':'mongodb+srv://example.invalid/',
                'MONGODB_DATABASE':'vani','RENDER':'true','GMAIL_ADDRESS':'sender@example.org',
                'GMAIL_APP_PASSWORD':'fixture'}
        errors,_=config_check.check_config(values,['email'])
        self.assertTrue(any('GMAIL_REFRESH_TOKEN' in item for item in errors))
        values.update(GMAIL_CLIENT_ID='fixture',GMAIL_CLIENT_SECRET='fixture',GMAIL_REFRESH_TOKEN='fixture')
        self.assertEqual(config_check.check_config(values,['email'])[0],[])


@unittest.skipUnless(importlib.util.find_spec('pymongo'), 'Install pymongo to check guard enforcement')
class MongoGuardTests(unittest.TestCase):
    def test_missing_transaction_guard_aborts_before_booking_work(self):
        database = MagicMock()
        database.__getitem__.return_value.update_one.return_value.matched_count = 0
        session = database.client.start_session.return_value
        session.in_transaction = True
        with self.assertRaisesRegex(RuntimeError, 'transaction guard missing'):
            with storage.MongoStore(database):
                self.fail('A booking transaction cannot proceed without its guard')
        session.abort_transaction.assert_called_once()
        session.end_session.assert_called_once()
        session.commit_transaction.assert_not_called()


if __name__ == "__main__":
    unittest.main()
