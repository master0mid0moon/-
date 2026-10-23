"""Regression checks for source and frozen worker launches."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import app_runtime


class RuntimeTests(unittest.TestCase):
    def test_source_worker_keeps_arguments_separate(self):
        program = Path('/source folder/basel_sunset.py')
        arguments = ['predict', '--output', '/my results/晚霞']
        with patch.object(sys, 'frozen', False, create=True):
            command = app_runtime.worker_command(program, arguments)
        self.assertEqual(command, [sys.executable, '-u', str(program), *arguments])

    def test_frozen_worker_does_not_require_python_or_source_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            (folder / 'BaselSunsetWorker.exe').touch()
            with patch.object(sys, 'frozen', True, create=True), \
                    patch.object(sys, 'executable', str(folder / 'BaselSunset.exe')):
                command = app_runtime.worker_command(Path('absent/weekly_forecast.py'), ['--help'])
            self.assertEqual(command, [str(folder / 'BaselSunsetWorker.exe'),
                                       '--worker', 'weekly_forecast.py', '--help'])

    def test_incomplete_windows_extraction_is_reported(self):
        with tempfile.TemporaryDirectory() as temporary, \
                patch.object(sys, 'frozen', True, create=True), \
                patch.object(sys, 'executable', str(Path(temporary) / 'BaselSunset.exe')):
            with self.assertRaisesRegex(FileNotFoundError, '完整解压'):
                app_runtime.worker_command('basel_sunset.py', [])

    def test_packaged_results_use_user_data_directory(self):
        user_data = Path('/user writable/BaselSunset')
        with patch.object(sys, 'frozen', True, create=True), \
                patch.object(app_runtime, 'default_history_path', return_value=user_data / 'history.sqlite3'):
            self.assertEqual(app_runtime.working_directory('/read only/bundle'), user_data)
        with patch.object(sys, 'frozen', False, create=True):
            self.assertEqual(app_runtime.working_directory('/source'), Path('/source'))

    def test_arbitrary_worker_names_are_rejected(self):
        with self.assertRaises(ValueError):
            app_runtime.worker_command('unrelated.py', [])

    def test_entry_point_dispatches_all_cli_workers(self):
        entry = Path(__file__).resolve().parents[1] / 'desktop_entry.py'
        for worker in sorted(app_runtime.WORKER_SCRIPTS):
            with self.subTest(worker=worker):
                run = subprocess.run([sys.executable, str(entry), '--worker', worker, '--help'],
                                     capture_output=True, encoding='utf-8', timeout=30)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertIn('usage:', run.stdout)


if __name__ == '__main__':
    unittest.main()
