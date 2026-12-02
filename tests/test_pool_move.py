"""llm-worker pool move: idle workers of a running pool change the server they take tasks for."""
import json
import os
import unittest
from unittest.mock import patch
from pool_fixture import BIN, PoolFixture
from _backends import atomic
from _worker_pool import create, identity

class PoolMove(PoolFixture):

    def owned(self, main, backends, count, models=()):
        """A pool recorded for the given main; its workers are not started yet."""
        with patch.dict(os.environ, self.env, clear=True):
            folder, data = create(self.repo, 'claude', count, backends, list(models), [], [], '')
            data['main_process'] = identity(main.pid)
            atomic(folder / 'pool.json', data)
        return (folder, data)

    def serve(self, folder, data):
        for slot in data['workers']:
            self.process([BIN / 'llm-worker', 'serve', '--pool-dir', folder, '--worker-id', slot['worker_id']])
        self.wait_for(lambda: len(self.live(folder)) == len(data['workers']))

    def move(self, *args, code=0):
        r = self.call(BIN / 'llm-worker', 'pool', 'move', *args, code=code)
        return json.loads(r.stdout) if code == 0 else r

    def saved(self, folder):
        return json.loads((folder / 'pool.json').read_text())

    def shares(self, folder):
        servers = [w['backend'] for w in self.saved(folder)['workers']]
        return {name: servers.count(name) for name in sorted(set(servers))}

    def task(self, folder, *args):
        return self.call(folder / 'worker-task', *args)

    def test_idle_workers_change_server_and_tasks_for_that_server_follow(self):
        self.add('one', 'model-one')
        main = self.sleeper()
        folder, data = self.owned(main, ['default:3', 'one:1'], '4')
        self.serve(folder, data)
        self.assertEqual(self.shares(folder), {'default': 3, 'one': 1})
        out = self.move('--main-pid', main.pid, '--from', 'default', '--to', 'one')
        self.assertEqual(out['pool_id'], data['pool_id'])
        self.assertEqual(out['workers'], {'default': 2, 'one': 2})
        self.assertEqual(len(out['moved']), 1)
        moved = out['moved'][0]
        self.assertEqual((moved['from'], moved['to']), ('default', 'one'))
        after = self.saved(folder)
        self.assertEqual(self.shares(folder), {'default': 2, 'one': 2})
        # Only the server of the moved worker changes; identity, order and labels stay.
        for key in ('pool_id', 'project', 'state_dir', 'task_command', 'main_process', 'created_at'):
            self.assertEqual(after[key], data[key], key)
        self.assertEqual([(w['worker_id'], w['label']) for w in after['workers']], [(w['worker_id'], w['label']) for w in data['workers']])
        before = {w['worker_id']: w['backend'] for w in data['workers']}
        self.assertEqual([w['worker_id'] for w in after['workers'] if w['backend'] != before[w['worker_id']]], [moved['worker_id']])
        # Two tasks for that server now run side by side, one of them on the moved worker, without restarting it.
        first = self.task(folder, 'submit', self.spec(backend='one', sleep=0.6)).stdout.strip()
        second = self.task(folder, 'submit', self.spec(backend='one', sleep=0.6)).stdout.strip()
        records = [json.loads(self.task(folder, 'wait', t, '--timeout', '10').stdout) for t in (first, second)]
        for record in records:
            self.assertEqual((record['state'], record['backend'], record['model']), ('succeeded', 'one', 'model-one'))
        self.assertEqual({r['worker_id'] for r in records}, {w['worker_id'] for w in after['workers'] if w['backend'] == 'one'})
        self.assertIn(moved['worker_id'], {r['worker_id'] for r in records})
        # Several at once, with the pool named instead of the main.
        out = self.move('--pool', data['pool_id'], '--from', 'default', '--to', 'one', '--count', '2')
        self.assertEqual(len(out['moved']), 2)
        self.assertEqual(out['workers'], {'one': 4})
        self.assertEqual(self.shares(folder), {'one': 4})

    def test_a_busy_worker_stays_and_a_request_that_cannot_be_met_moves_nothing(self):
        self.add('one', 'model-one')
        main = self.sleeper()
        folder, data = self.owned(main, ['default'], '2')
        self.serve(folder, data)
        busy = self.task(folder, 'submit', self.spec(sleep=3)).stdout.strip()

        def running():
            return json.loads(self.task(folder, 'status', busy).stdout)['state'] == 'running'
        self.wait_for(running)
        worker = json.loads(self.task(folder, 'status', busy).stdout)['worker_id']
        self.move('--main-pid', main.pid, '--from', 'default', '--to', 'one', '--count', '2', code=1)
        self.assertEqual(self.shares(folder), {'default': 2})
        out = self.move('--main-pid', main.pid, '--from', 'default', '--to', 'one')
        self.assertNotEqual(out['moved'][0]['worker_id'], worker)
        self.assertEqual(self.shares(folder), {'default': 1, 'one': 1})
        self.move('--main-pid', main.pid, '--from', 'default', '--to', 'one', code=1)
        record = json.loads(self.task(folder, 'wait', busy, '--timeout', '10').stdout)
        self.assertEqual((record['state'], record['backend'], record['worker_id']), ('succeeded', 'default', worker))

    def test_workers_that_are_not_serving_or_have_a_fixed_model_are_not_moved(self):
        self.add('one', 'model-one')
        main = self.sleeper()
        idle, _ = self.owned(main, ['default'], '1')
        self.move('--pool', idle.name, '--from', 'default', '--to', 'one', code=1)
        fixed, data = self.owned(main, ['default'], '1', models=['mock-default'])
        self.serve(fixed, data)
        self.move('--pool', fixed.name, '--from', 'default', '--to', 'one', code=1)
        for folder in (idle, fixed):
            self.assertEqual(self.shares(folder), {'default': 1})

    def test_bad_requests_are_refused(self):
        self.add('one', 'model-one')
        main = self.sleeper()
        gone = self.sleeper()
        gone.terminate()
        gone.wait()
        folder, data = self.owned(main, ['default'], '2')
        self.serve(folder, data)
        for args in (('--main-pid', main.pid, '--from', 'default', '--to', 'missing'),
                     ('--main-pid', main.pid, '--from', 'default', '--to', 'default'),
                     ('--main-pid', gone.pid, '--from', 'default', '--to', 'one'),
                     ('--pool', 'p-' + '0' * 32, '--from', 'default', '--to', 'one')):
            r = self.move(*args, code=2)
            self.assertIn('llm-worker pool:', r.stderr)
        self.move('--main-pid', main.pid, '--from', 'default', '--to', 'one', '--count', '0', code=2)
        self.assertEqual(self.shares(folder), {'default': 2})
if __name__ == '__main__':
    unittest.main()
