"""Offline checks for the cloud launcher; no database or network access."""
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import run_production


class ProductionLauncherTests(unittest.TestCase):
    def test_requires_explicit_mongo_and_port(self):
        for env in ({}, {'VANI_STORAGE': 'sqlite', 'PORT': '10000'},
                    {'VANI_STORAGE': 'mongodb', 'PORT': '10000'},
                    {'VANI_STORAGE': 'mongodb', 'MONGODB_URI': 'example'}):
            with self.subTest(env_keys=list(env)), patch.dict(os.environ, env, clear=True), \
                    patch.object(run_production.os, 'execv') as execute:
                with self.assertRaises(SystemExit):
                    run_production.main()
                execute.assert_not_called()

    def test_launch_runs_additive_upgrade_before_server(self):
        env = {'VANI_STORAGE': 'mongodb', 'MONGODB_URI': 'example', 'PORT': '10000'}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(run_production.os, 'chdir') as chdir, \
                patch.object(run_production.runpy, 'run_path') as upgrade, \
                patch.object(run_production.os, 'execv') as execute:
            run_production.main()
            self.assertEqual(os.environ['VANI_SKIP_STARTUP_SETUP'], '1')
            root = Path(run_production.__file__).resolve().parents[1]
            upgrade.assert_called_once_with(str(root / 'scripts' / 'upgrade_runtime.py'),
                                            run_name='__main__')
            chdir.assert_called_once_with(root)
            execute.assert_called_once_with(run_production.sys.executable,
                                            [run_production.sys.executable, str(root / 'scripts/serve.py')])


if __name__ == '__main__':
    unittest.main()
