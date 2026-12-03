"""Registry, owned pools and actual managed processes; no model/server required."""
import json
import os
from pathlib import Path
import time
import unittest
from unittest.mock import patch
import sys
from pool_fixture import BIN, PoolFixture
from _worker_pool import create, identity, manifest, stop
KIT = Path(__file__).resolve().parents[1]

class Pools(PoolFixture):

    def add(self, name, model, **kwargs):
        env = dict(self.env, TEST_PRIVATE_KEY='private-' + name + '-secret-123456')
        return self.call(BIN / 'llm-backend', 'add', name, '--url', 'https://' + name + '.invalid', '--model', model, '--auth', 'api_key', '--key-env', 'TEST_PRIVATE_KEY', env=env, **kwargs)

    def pool(self, backends=None, labels=None, count='2', repo=None):
        with patch.dict(os.environ, self.env, clear=True):
            folder, data = create(repo or self.repo, 'claude', count, backends or ['default'], [], [], labels or [], 'my suffix')
        return (folder, data)

    def project_parallel(self, limit):
        with (self.root / 'conf/env').open('a') as out:
            out.write('export LLM_PROJECT_PARALLEL=' + str(limit) + '\n')

    def submit(self, folder, model=None, role='implementer', repo=None, **extra):
        env = dict(self.env, LLM_POOL_DIR=str(folder), LLM_TASK_HOME=str(folder / 'tasks'))
        spec = dict(purpose='pool fixture', repository=str(repo or self.repo), instructions=json.dumps(extra), role=role, allowed_paths=['reports/'], verify=['test -s reports/model.txt'], timeout=8, verify_timeout=2)
        if model:
            spec['model'] = model
        path = self.root / ('spec-' + str(time.monotonic_ns()) + '.json')
        path.write_text(json.dumps(spec))
        task = self.call(BIN / 'worker-task', 'submit', path, env=env).stdout.strip()
        return (task, env)

    def serve(self, folder, slot):
        return self.process([BIN / 'llm-worker', 'serve', '--pool-dir', str(folder), '--worker-id', slot['worker_id']])

    def result(self, task, env):
        return json.loads(self.call(BIN / 'worker-task', 'wait', task, '--timeout', '10', env=env).stdout)

    def test_multiple_servers_models_and_private_credentials_survive_update(self):
        result = self.add('one', 'model-one')
        self.add('two', 'model-two')
        self.assertNotIn('private-one-secret', result.stdout + result.stderr)
        self.call(BIN / 'llm-backend', 'model-add', 'one', 'review-one', '--roles', 'reviewer', '--context', '65536')
        listed = json.loads(self.call(BIN / 'llm-backend', 'list').stdout)
        self.assertNotIn('private-', json.dumps(listed))
        self.assertEqual(len(next((x for x in listed if x['name'] == 'one'))['models']), 2)
        self.assertEqual((self.root / 'conf/backends/one.json').stat().st_mode & 511, 384)
        self.add('one', 'model-one', code=2)

    def test_two_owned_workers_route_backend_models_and_preserve_source(self):
        self.add('one', 'model-one')
        self.add('two', 'model-two')
        labels = ['llm-worker-fast v2', 'llm-worker-내것 ;$(touch SHOULD_NOT_EXIST)']
        folder, data = self.pool(['one', 'two'], labels)
        for slot in data['workers']:
            self.serve(folder, slot)
        time.sleep(0.2)
        self.assertFalse((self.root / 'called').exists(), 'idle workers must not invoke the model')
        a, env = self.submit(folder, sleep=0.4)
        b, _ = self.submit(folder, sleep=0.4)
        one = self.result(a, env)
        two = self.result(b, env)
        self.assertEqual({one['worker_id'], two['worker_id']}, {w['worker_id'] for w in data['workers']})
        self.assertEqual({one['backend'], two['backend']}, {'one', 'two'})
        self.assertEqual({one['model'], two['model']}, {'model-one', 'model-two'})
        self.assertNotEqual(one['worktree'], two['worktree'])
        for record in (one, two):
            self.assertTrue(record['verification_valid'])
            self.assertNotIn('private-', Path(record['logs']['worker_stderr']).read_text())
        self.assertEqual(self.call('git', 'status', '--porcelain', cwd=self.repo).stdout, '')
        listed = json.loads(self.call(BIN / 'llm-worker', 'list').stdout)
        self.assertEqual([s['label'] for s in listed[0]['workers']], labels)
        self.assertTrue(all((s['owned'] for s in listed[0]['workers'])))
        self.assertFalse((self.repo / 'SHOULD_NOT_EXIST').exists())

    def test_role_routing_uses_registered_model_without_name_guessing(self):
        self.add('one', 'implementation')
        self.call(BIN / 'llm-backend', 'model-add', 'one', 'a-completely-different-name', '--roles', 'reviewer')
        folder, data = self.pool(['one'], count='1')
        self.serve(folder, data['workers'][0])
        task, env = self.submit(folder, role='reviewer')
        record = self.result(task, env)
        self.assertEqual(record['model'], 'a-completely-different-name')

    def test_auto_worker_allocation_honors_server_capacity(self):
        self.project_parallel(8)
        self.call_backend_capacity('small', 1)
        self.call_backend_capacity('large', 3)
        folder, data = self.pool(['small', 'large'], count='auto')
        self.assertEqual(len(data['workers']), 8)
        self.assertEqual(sum((w['backend'] == 'small' for w in data['workers'])), 2)
        self.assertEqual(sum((w['backend'] == 'large' for w in data['workers'])), 6)
        self.assertFalse((self.root / 'called').exists())

    def call_backend_capacity(self, name, capacity):
        self.call(BIN / 'llm-backend', 'add', name, '--url', 'https://' + name + '.invalid', '--model', name, '--max-parallel', str(capacity))

    def test_auto_worker_count_follows_the_project_limit_not_server_capacity(self):
        self.call_backend_capacity('one', 1)
        self.assertEqual(len(self.pool(['one'], count='auto')[1]['workers']), 3)
        self.project_parallel(4)
        self.assertEqual(len(self.pool(['one'], count='auto')[1]['workers']), 4)
        with patch.dict(os.environ, self.env, clear=True):
            folder, data = create(self.repo, 'claude', 'auto', ['one'], [], [], [], 'capped', 2)
        self.assertEqual(len(data['workers']), 2)
        self.project_parallel(0)
        with patch.dict(os.environ, self.env, clear=True), self.assertRaises(ValueError):
            create(self.repo, 'claude', 'auto', ['one'], [], [], [], 'invalid')

    def test_project_limit_is_shared_by_its_pools_and_does_not_block_other_projects(self):
        self.project_parallel(1)
        other = self.root / 'other-project'
        other.mkdir()
        (other / 'source.txt').write_text('base')
        self.call('git', 'init', '-q', cwd=other)
        self.call('git', 'add', 'source.txt', cwd=other)
        self.call('git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@local', 'commit', '-qm', 'base', cwd=other)
        first, one = self.pool(count='1')
        second, two = self.pool(count='1')
        third, three = self.pool(count='1', repo=other)
        for folder, data in ((first, one), (second, two), (third, three)):
            self.serve(folder, data['workers'][0])
        a, ea = self.submit(first, sleep=2.5)
        end = time.monotonic() + 5
        while time.monotonic() < end:
            if json.loads((first / 'tasks' / a / 'state.json').read_text())['state'] == 'running':
                break
            time.sleep(0.02)
        b, eb = self.submit(second)
        c, ec = self.submit(third, repo=other)
        # Same server throughout: the other project runs at once, the same project waits for its slot.
        self.assertEqual(self.result(c, ec)['state'], 'succeeded')
        self.assertEqual(json.loads((first / 'tasks' / a / 'state.json').read_text())['state'], 'running')
        self.assertEqual(json.loads((second / 'tasks' / b / 'state.json').read_text())['state'], 'queued')
        status = json.loads((second / 'workers' / (two['workers'][0]['worker_id'] + '.json')).read_text())
        self.assertEqual((status['state'], status['task_id']), ('waiting_project', b))
        self.assertEqual(self.result(a, ea)['state'], 'succeeded')
        self.assertEqual(self.result(b, eb)['state'], 'succeeded')

    def test_launch_and_submit_from_a_repository_subdirectory(self):
        subdir=self.repo/'subdirectory';subdir.mkdir()
        with patch.dict(os.environ,self.env,clear=True):folder,data=create(subdir,'claude','1',['default'],[],[],[],'subdir')
        self.assertEqual(data['project'],str(self.repo))
        self.serve(folder,data['workers'][0])
        spec=self.root/'subdir-spec.json';spec.write_text(json.dumps(dict(purpose='subdir',repository=str(subdir),instructions='{}',allowed_paths=['reports/'],verify=['test -s reports/model.txt'])))
        env=dict(self.env,LLM_POOL_DIR=str(folder),LLM_TASK_HOME=data['state_dir'])
        task=self.call(BIN/'worker-task','submit',spec,env=env).stdout.strip()
        self.assertEqual(self.result(task,env)['state'],'succeeded')

    def test_foreign_worker_id_and_project_are_not_owned(self):
        first, data = self.pool()
        second, other = self.pool()
        path = self.root / 'foreign.json'
        path.write_text(json.dumps(dict(purpose='foreign', repository=str(self.repo), instructions='bad', worker_id=other['workers'][0]['worker_id'], allowed_paths=['reports/'], verify=['true'])))
        env = dict(self.env, LLM_POOL_DIR=str(first), LLM_TASK_HOME=str(first / 'tasks'))
        self.call(BIN / 'worker-task', 'submit', path, env=env, code=2)
        with patch.dict(os.environ, self.env, clear=True):
            changed = json.loads((first / 'pool.json').read_text())
            changed['owner_uid'] += 1
            (first / 'pool.json').write_text(json.dumps(changed))
            with self.assertRaises(ValueError):
                manifest(first)
            changed['owner_uid'] = os.getuid()
            (first / 'pool.json').write_text(json.dumps(changed))

    def test_explicit_profile_model_takes_precedence_over_automatic_role_routing(self):
        self.add('one', 'general-model')
        self.call(BIN / 'llm-backend', 'model-add', 'one', 'profile-model')
        conf = self.root / 'conf'
        (conf / 'env.impl').write_text((conf / 'env').read_text().replace('mock-default', 'profile-model'))
        with patch.dict(os.environ, self.env, clear=True):
            folder, data = create(self.repo, 'claude', '1', ['one'], [], ['impl'], [], 'profile')
        self.serve(folder, data['workers'][0])
        task, env = self.submit(folder)
        self.assertEqual(self.result(task, env)['model'], 'profile-model')

    def test_default_backend_selection_and_unknown_model_fail_closed(self):
        self.add('one', 'model-one')
        self.call(BIN / 'llm-backend', 'default', 'one')
        task_spec = self.root / 'standalone.json'
        task_spec.write_text(json.dumps(dict(purpose='standalone', repository=str(self.repo), instructions='{}', allowed_paths=['reports/'], verify=['test "$(cat reports/model.txt)" = model-one'])))
        task = self.call(BIN / 'worker-task', 'submit', task_spec).stdout.strip()
        self.call(BIN / 'worker-task', 'run', task)
        self.call(BIN / 'llm-worker', '--backend', 'one', '--model', 'missing', '-p', '{}', code=2)

    def test_stopping_one_owned_pool_does_not_cancel_another(self):
        first, one = self.pool(count='1')
        second, two = self.pool(count='1')
        self.serve(first, one['workers'][0])
        self.serve(second, two['workers'][0])
        a, ea = self.submit(first, sleep=4)
        b, eb = self.submit(second, sleep=0.5)
        end = time.monotonic() + 5
        while time.monotonic() < end:
            state = json.loads((first / 'tasks' / a / 'state.json').read_text())
            if state['state'] == 'running' and state.get('child'):
                break
            time.sleep(0.03)
        with patch.dict(os.environ, self.env, clear=True):
            stop(first)
        cancelled = json.loads(self.call(BIN / 'worker-task', 'wait', a, '--timeout', '6', env=ea, code=1).stdout)
        self.assertEqual(cancelled['state'], 'cancelled')
        self.assertEqual(self.result(b, eb)['state'], 'succeeded')

    def test_worker_cancels_its_task_and_leaves_when_the_recorded_main_dies(self):
        folder, data = self.pool(count='1')
        main = self.sleeper()
        data['main_process'] = identity(main.pid)
        (folder / 'pool.json').write_text(json.dumps(data))
        worker = self.serve(folder, data['workers'][0])
        task, env = self.submit(folder, sleep=6)
        end = time.monotonic() + 5
        while time.monotonic() < end:
            state = json.loads((folder / 'tasks' / task / 'state.json').read_text())
            if state['state'] == 'running' and state.get('child'):
                break
            time.sleep(0.02)
        time.sleep(2.2)
        self.assertIsNone(worker.poll(), 'a living main keeps its worker')
        main.kill()
        main.wait()
        self.assertEqual(worker.wait(timeout=8), 0)
        self.assertEqual(json.loads((folder / 'tasks' / task / 'state.json').read_text())['state'], 'cancelled')
        status = json.loads((folder / 'workers' / (data['workers'][0]['worker_id'] + '.json')).read_text())
        self.assertEqual(status['state'], 'stopped')

    def test_pool_task_command_keeps_ownership_when_main_shell_filters_environment(self):
        folder, data = self.pool(count='1')
        self.serve(folder, data['workers'][0])
        spec = self.root / 'filtered.json'
        spec.write_text(json.dumps(dict(purpose='filtered shell', repository=str(self.repo), instructions='{}', allowed_paths=['reports/'], verify=['test -s reports/model.txt'])))
        # Bytecode caches written into the checkout would count as changes in a managed worktree.
        minimal = {'HOME': self.env['HOME'], 'PATH': os.defpath, 'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1'}
        task = self.call(folder / 'worker-task', 'submit', spec, env=minimal).stdout.strip()
        record = json.loads(self.call(folder / 'worker-task', 'wait', task, '--timeout', '10', env=minimal).stdout)
        self.assertEqual(record['state'], 'succeeded')
        self.assertEqual(record['worker_id'], data['workers'][0]['worker_id'])

    def shares(self, backends, count):
        with patch.dict(os.environ, self.env, clear=True):
            folder, data = create(self.repo, 'claude', count, backends, [], [], [], '')
        return {name: [w['backend'] for w in data['workers']].count(name) for name in dict.fromkeys(w['backend'] for w in data['workers'])}

    def test_pool_without_named_servers_uses_the_configured_list_and_weights(self):
        self.add('one', 'model-one')
        self.add('two', 'model-two')
        self.assertEqual(self.shares([], '4'), {'default': 4})
        (self.root / 'conf/pool-backends').write_text('default:4, one:3\ntwo:1\n')
        self.assertEqual(self.shares([], '8'), {'default': 4, 'one': 3, 'two': 1})
        self.assertEqual(self.shares([], '4'), {'default': 2, 'one': 1, 'two': 1})
        # Servers named for one pool win over the configured list, and may carry their own weights.
        self.assertEqual(self.shares(['one:3', 'two'], '4'), {'one': 3, 'two': 1})
        self.assertEqual(self.shares(['two'], '2'), {'two': 2})
        for bad in ('one:0', 'one:x', 'one:', 'missing:2'):
            with self.assertRaises((ValueError, OSError)):
                self.shares([bad], '2')
        (self.root / 'conf/pool-backends').write_text('default,missing\n')
        with self.assertRaises((ValueError, OSError)):
            self.shares([], '2')
if __name__ == '__main__':
    unittest.main()
