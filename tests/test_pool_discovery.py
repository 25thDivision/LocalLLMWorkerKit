"""worker-task finds the pool of the main session it was called from, without a launcher-provided environment."""
import json
import os
import subprocess
import unittest
from unittest.mock import patch
from pool_fixture import BIN, PoolFixture
from _backends import atomic
from _worker_pool import create, identity

class PoolDiscovery(PoolFixture):

    def owned(self, main_pid, count='1'):
        """A pool whose recorded main is the given process; this test process is an ancestor of every worker-task it runs."""
        with patch.dict(os.environ, self.env, clear=True):
            folder, data = create(self.repo, 'claude', count, ['default'], [], [], [], '')
            data['main_process'] = identity(main_pid)
            atomic(folder / 'pool.json', data)
        return (folder, data)

    def task(self, *args, env=None, code=0):
        return self.call(BIN / 'worker-task', *args, env=env, code=code)

    def submit(self, *args, env=None):
        return self.task(*args, 'submit', self.spec(), env=env).stdout.strip()

    def kept(self, store, task):
        return (store / task / 'state.json').is_file()

    def test_calls_from_the_main_reach_its_pool_and_run_there(self):
        folder, data = self.owned(os.getpid(), '2')
        for slot in data['workers']:
            self.process([BIN / 'llm-worker', 'serve', '--pool-dir', folder, '--worker-id', slot['worker_id']])
        task = self.submit()
        self.assertTrue(self.kept(folder / 'tasks', task))
        record = json.loads(self.task('wait', task, '--timeout', '10').stdout)
        self.assertEqual(record['state'], 'succeeded')
        self.assertTrue(record['verification_valid'])
        self.assertIn(record['worker_id'], [w['worker_id'] for w in data['workers']])
        self.assertEqual(json.loads(self.task('status', task).stdout)['task_id'], task)
        self.assertEqual(json.loads(self.task('result', task).stdout)['state'], 'succeeded')
        self.assertFalse(self.legacy.exists())

    def test_the_newest_live_pool_of_the_main_is_used(self):
        first, _ = self.owned(os.getpid())
        second, _ = self.owned(os.getpid())
        self.assertTrue(self.kept(second / 'tasks', self.submit()))
        # A stopped pool no longer counts.
        (second / 'STOP').touch()
        self.assertTrue(self.kept(first / 'tasks', self.submit()))

    def test_pools_of_other_stopped_or_dead_mains_are_not_used(self):
        other = self.sleeper()
        gone = self.sleeper()
        gone.terminate()
        gone.wait()
        stopped, _ = self.owned(os.getpid())
        (stopped / 'STOP').touch()
        folders = [self.owned(other.pid)[0], self.owned(gone.pid)[0], stopped]
        self.assertTrue(self.kept(self.legacy, self.submit()))
        for folder in folders:
            self.assertEqual(list((folder / 'tasks').glob('t-*')), [])

    def test_an_explicit_pool_is_used_whoever_its_main_is(self):
        other = self.sleeper()
        folder, data = self.owned(other.pid)
        by_id = self.submit('--pool', data['pool_id'])
        by_path = self.submit('--pool', folder)
        for task in (by_id, by_path):
            self.assertTrue(self.kept(folder / 'tasks', task))
        self.assertEqual(json.loads(self.task('--pool', data['pool_id'], 'status', by_id).stdout)['state'], 'queued')
        r = self.task('--pool', 'p-' + '0' * 32, 'submit', self.spec(), code=2)
        self.assertIn('worker-task:', r.stderr)
        self.assertFalse(self.legacy.exists())

    def test_explicit_state_and_launcher_environment_come_before_discovery(self):
        mine, _ = self.owned(os.getpid())
        elsewhere = self.root / 'elsewhere'
        self.assertTrue(self.kept(elsewhere, self.submit(env=dict(self.env, LLM_TASK_HOME=str(elsewhere)))))
        flagged = self.root / 'flagged'
        self.assertTrue(self.kept(flagged, self.submit('--state-dir', flagged)))
        # A launcher-provided pool wins even when the calling main has a newer pool of its own.
        other = self.sleeper()
        launched, _ = self.owned(other.pid)
        newest, _ = self.owned(os.getpid())
        env = dict(self.env, LLM_POOL_DIR=str(launched), LLM_TASK_HOME=str(launched / 'tasks'))
        self.assertTrue(self.kept(launched / 'tasks', self.submit(env=env)))
        # A managed worker never reaches the pool of the main above it.
        self.assertTrue(self.kept(self.legacy, self.submit(env=dict(self.env, LLM_TASK_MANAGED='1'))))
        for folder in (mine, newest):
            self.assertEqual(list((folder / 'tasks').glob('t-*')), [])
if __name__ == '__main__':
    unittest.main()
