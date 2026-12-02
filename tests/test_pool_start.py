"""Launcher-free pools: llm-worker pool start/show/stop for a main session that is already running."""
import json
import os
from pathlib import Path
import unittest
from pool_fixture import BIN, PoolFixture
from _worker_pool import identity

class PoolStart(PoolFixture):

    def pool(self, command, *args, code=0, env=None):
        r = self.call(BIN / 'llm-worker', 'pool', command, *args, code=code, env=env)
        return json.loads(r.stdout) if code == 0 else r

    def start(self, main, *args):
        return self.pool('start', '-C', self.repo, '--main-pid', main.pid, *args)

    def test_start_records_the_main_and_leaves_detached_workers_that_run_tasks(self):
        main = self.sleeper()
        data = self.start(main, '-w', '2', '--session-id', 'session-abc')
        folder = Path(data['pool_dir'])
        self.assertEqual(folder, self.root / 'pools' / data['pool_id'])
        self.assertEqual(data['project'], str(self.repo))
        self.assertEqual(data['state_dir'], str(folder / 'tasks'))
        self.assertEqual(data['task_command'], str(folder / 'worker-task'))
        self.assertEqual(data['main_process'], identity(main.pid))
        self.assertEqual((data['session_id'], data['native_agents'], data['reused']), ('session-abc', 'selective', False))
        self.assertEqual([w['backend'] for w in data['workers']], ['default', 'default'])
        saved = json.loads((folder / 'pool.json').read_text())
        for key in ('pool_id', 'project', 'workers', 'main_process', 'session_id', 'native_agents'):
            self.assertEqual(saved[key], data[key], key)
        # The command returns only after every worker reported in, and none of them stays in the caller's session.
        workers = self.live(folder)
        self.assertEqual(len(workers), 2)
        for pid in workers:
            self.assertNotEqual(os.getsid(pid), os.getsid(0))
        self.assertFalse((self.root / 'called').exists(), 'idle workers must not invoke the model')
        task = self.call(data['task_command'], 'submit', self.spec()).stdout.strip()
        record = json.loads(self.call(data['task_command'], 'wait', task, '--timeout', '10').stdout)
        self.assertEqual(record['state'], 'succeeded')
        self.assertTrue(record['verification_valid'])
        self.assertIn(record['worker_id'], [w['worker_id'] for w in data['workers']])
        # The same main gets its live pool back instead of a second one.
        again = self.start(main, '-w', '2')
        self.assertEqual((again['pool_id'], again['reused']), (data['pool_id'], True))
        self.assertEqual(len(list((self.root / 'pools').glob('p-*'))), 1)
        self.assertEqual(sorted(self.live(folder)), sorted(workers))
        main.terminate()
        main.wait()
        self.wait_for(lambda: not self.live(folder))

    def test_main_is_found_from_the_environment_or_the_nearest_claude_ancestor(self):
        main = self.sleeper()
        data = self.pool('start', '-C', self.repo, '-w', '1', env=dict(self.env, CLAUDE_PID=str(main.pid), CLAUDE_CODE_SESSION_ID='from-env'))
        self.assertEqual(data['main_process'], identity(main.pid))
        self.assertEqual(data['session_id'], 'from-env')
        self.assertEqual(self.pool('stop', '--main-pid', main.pid), {'stopped': [data['pool_id']]})
        # No usable hint: the nearest ancestor that is a claude process is the main.
        fake = self.root / 'main session'
        fake.mkdir()
        (fake / 'claude').write_text('#!/bin/bash\n"$@" > "$POOL_OUT"\nsleep 60\n')
        (fake / 'claude').chmod(493)
        out = self.root / 'pool-out.json'
        session = self.process([fake / 'claude', BIN / 'llm-worker', 'pool', 'start', '-C', self.repo, '-w', '1'], env=dict(self.env, POOL_OUT=str(out), CLAUDE_PID='not-a-pid'))

        def printed():
            try:
                return json.loads(out.read_text())
            except (OSError, ValueError):
                return None
        self.wait_for(printed, 15)
        found = printed()
        self.assertEqual(found['main_process'], identity(session.pid))
        self.assertEqual((found['session_id'], found['reused']), ('', False))
        self.assertEqual(len(self.live(found['pool_dir'])), 1)
        os.killpg(session.pid, 15)
        session.wait()
        self.wait_for(lambda: not self.live(found['pool_dir']))

    def test_a_main_that_is_not_running_is_refused_without_leaving_a_pool(self):
        gone = self.sleeper()
        gone.terminate()
        gone.wait()
        r = self.pool('start', '-C', self.repo, '--main-pid', gone.pid, code=2)
        self.assertIn('main process', r.stderr)
        self.assertEqual(list((self.root / 'pools').glob('p-*')), [])

    def test_show_and_stop_follow_the_main_and_leave_other_pools_alone(self):
        self.add('one', 'model-one')
        main, other = self.sleeper(), self.sleeper()
        data = self.start(main, '-w', '2', '-B', 'default,one', '--native-agents', 'off', '--label', 'first worker')
        folder = Path(data['pool_dir'])
        self.assertEqual(sorted(w['backend'] for w in data['workers']), ['default', 'one'])
        self.assertEqual((data['native_agents'], data['session_id'], data['workers'][0]['label']), ('off', '', 'first worker'))
        shown = self.pool('show', '--main-pid', main.pid)
        self.assertEqual((shown['pool_id'], shown['main_process'], shown['native_agents']), (data['pool_id'], data['main_process'], 'off'))
        self.pool('show', '--main-pid', other.pid, code=1)
        mine = self.start(other, '-w', '1')
        self.assertNotEqual(mine['pool_id'], data['pool_id'])
        self.assertEqual(self.pool('stop', '--main-pid', main.pid), {'stopped': [data['pool_id']]})
        self.assertTrue((folder / 'STOP').exists())
        self.wait_for(lambda: not self.live(folder))
        self.assertEqual(len(self.live(mine['pool_dir'])), 1)
        self.pool('show', '--main-pid', main.pid, code=1)
        self.assertEqual(self.pool('stop', '--main-pid', main.pid), {'stopped': []})
        fresh = self.start(main, '-w', '1')
        self.assertFalse(fresh['reused'])
        self.assertNotEqual(fresh['pool_id'], data['pool_id'])
if __name__ == '__main__':
    unittest.main()
