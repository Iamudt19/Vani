"""Deployment startup never imports demo data or writes runtime schema."""
import os
from pathlib import Path
import runpy
import sys
import unittest
from unittest.mock import MagicMock,patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'server/voice'))


class StartupTests(unittest.TestCase):
    def test_normal_launcher_does_not_seed_or_migrate(self):
        from scripts import serve
        with patch.dict(os.environ,PORT='0',VANI_STORAGE='mongodb',
                        MONGODB_URI='mongodb://unused-test-only',MONGODB_DATABASE='vani_test_startup',
                        VANI_PUBLIC_WORKFLOW='directory'), patch.object(serve.runpy,'run_path') as execute, \
                patch.object(serve.os,'chdir'),patch('care.setup') as seed, \
                patch('storage.ensure_mongo_schema') as schema:
            serve.main()
            seed.assert_not_called();schema.assert_not_called()
            self.assertTrue(execute.call_args.args[0].endswith('careplus_app.py'))

    def test_public_app_startup_only_checks_existing_mongo_metadata(self):
        db=MagicMock()
        db.__getitem__.return_value.find_one.return_value={'_id':'migration:careplus'}
        db.list_collection_names.return_value=['hospital','durable_jobs']
        with patch.dict(os.environ,PORT='0',VANI_STORAGE='mongodb',VANI_PUBLIC_WORKFLOW='booking',
                        VANI_SESSION_SECRET='startup-test-secret-minimum-32-characters',
                        VANI_DEMO_MODE='false',VANI_TTS_MODE='browser'), \
                patch('storage.database',return_value=db),patch('storage.ensure_mongo_schema') as schema, \
                patch('care.setup') as seed,patch('booking.setup') as booking_schema, \
                patch('desk.setup') as desk_schema:
            runpy.run_path(str(ROOT/'server/voice/careplus_app.py'),run_name='startup_readonly_test')
            seed.assert_not_called();schema.assert_not_called()
            booking_schema.assert_not_called();desk_schema.assert_not_called()
            db.__getitem__.return_value.update_one.assert_not_called()


if __name__=='__main__':unittest.main()
