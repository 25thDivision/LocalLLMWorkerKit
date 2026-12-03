"""Fresh HOME, paths with spaces and offline managed task; the plugin ships no installer."""
import json
import os
from pathlib import Path
import shutil
import sys
import unittest
from pool_fixture import BIN, PLUGIN, PoolFixture

DOCTOR = PLUGIN / 'libexec/worker-doctor'


class FreshHome(PoolFixture):
    INSTALLED = False

    def test_fresh_clone_install_and_managed_task_from_installed_commands(self):
        self.repo.rename(self.root / 'my project')
        self.repo = self.root / 'my project'
        home = self.root / 'another user'
        home.mkdir()
        self.env['HOME'] = str(home)
        self.register('fresh', 'fresh-model')
        task = self.call(BIN / 'worker-task', 'submit', self.spec()).stdout.strip()
        result = json.loads(self.call(BIN / 'worker-task', 'run', task).stdout)
        self.assertEqual(result['state'], 'succeeded')
        self.assertTrue(Path(result['worktree']).is_relative_to(self.root))
        self.assertFalse((self.repo / 'reports/model.txt').exists())
        self.assertEqual(self.call('git', 'status', '--porcelain', cwd=self.repo).stdout, '')

    def test_doctor_fails_on_old_or_missing_cli_without_creating_settings(self):
        (self.mock / 'claude').unlink()
        # A machine-wide claude in the system path must not stand in for the removed one.
        system = self.root / 'system bin'
        system.mkdir()
        for folder in os.defpath.split(os.pathsep):
            for item in (os.scandir(folder) if os.path.isdir(folder) else ()):
                if item.name != 'claude' and not os.path.lexists(system / item.name):
                    (system / item.name).symlink_to(item.path)
        self.env['PATH'] = str(self.mock) + os.pathsep + str(system)
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        r = self.call(DOCTOR, code=1)
        self.assertIn('[FAIL] claude', r.stdout)
        self.assertFalse(conf.exists())
        old = self.mock / 'claude'
        old.write_text('#!/bin/sh\necho 2.1.100\n')
        old.chmod(0o755)
        r = self.call(DOCTOR, code=1)
        self.assertIn('[FAIL] Claude version', r.stdout)
        self.assertFalse(conf.exists())


if __name__ == '__main__':
    unittest.main()
