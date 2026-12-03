"""No install script: registering a server with llm-backend is all the setup the plugin needs."""
import json
import os
from pathlib import Path
from string import Template
import time
from pool_fixture import BIN, PLUGIN, PoolFixture

DOCTOR = PLUGIN / 'libexec/worker-doctor'
CONTEXT_LINE = 'Use the configured context budget; keep evidence concise.'
SPY = "#!/usr/bin/env python3\nimport json,os,sys\nfrom pathlib import Path\nif '--version' in sys.argv:print('2.1.314');raise SystemExit(0)\nif '--help' in sys.argv:print('--name --settings --tools --append-system-prompt');raise SystemExit(0)\nPath(os.environ['SPY_OUT']).write_text(json.dumps({'argv':sys.argv[1:],'model':os.environ.get('ANTHROPIC_MODEL'),'url':os.environ.get('ANTHROPIC_BASE_URL')}))\nprint(json.dumps({'is_error':False,'result':'done'}))\n"


class Launch(PoolFixture):

    def worker(self, *args, env=None, code=0):
        """Run llm-worker against a claude stand-in that records how it was called."""
        (self.mock / 'claude').write_text(SPY)
        out = self.root / 'spy.json'
        if out.exists():
            out.unlink()
        r = self.call(BIN / 'llm-worker', *args, '-p', '{}', env=dict(env or self.env, SPY_OUT=str(out)), code=code)
        if code:
            self.assertFalse(out.exists(), 'claude must not start')
            self.assertNotIn('Traceback', r.stderr)
            self.assertNotIn('install.sh', r.stderr)
            return r
        record = json.loads(out.read_text())
        record['prompt'] = record['argv'][record['argv'].index('--append-system-prompt') + 1]
        return record

    def rendered(self, model):
        text = (PLUGIN / 'prompts/worker.md.tmpl').read_text()
        return Template(text).safe_substitute(LLM_MODEL=model, CONTEXT_LINE=CONTEXT_LINE, ROLE_SECTION='').strip()

    def pool(self, command, *args, code=0):
        r = self.call(BIN / 'llm-worker', 'pool', command, *args, code=code)
        return json.loads(r.stdout) if code == 0 else r


class Registered(Launch):
    INSTALLED = False

    def setUp(self):
        super().setUp()
        self.conf = Path(self.env['LLM_WORKER_CONF_DIR'])

    def test_one_registered_server_is_enough_for_a_pool_and_a_task(self):
        self.assertFalse(self.conf.exists())
        self.register('solo', 'mock-solo')
        self.assertEqual([s['name'] for s in json.loads(self.call(BIN / 'llm-backend', 'list').stdout)], ['solo'])
        main = self.sleeper()
        data = self.pool('start', '-C', self.repo, '--main-pid', main.pid, '-w', '2')
        self.assertEqual([w['backend'] for w in data['workers']], ['solo', 'solo'])
        task = self.call(data['task_command'], 'submit', self.spec()).stdout.strip()
        record = json.loads(self.call(data['task_command'], 'wait', task, '--timeout', '10').stdout)
        self.assertEqual((record['state'], record['verification_valid'], record['artifacts_complete']), ('succeeded', True, True), record)
        self.assertEqual((record['backend'], record['model']), ('solo', 'mock-solo'))
        self.assertEqual((Path(record['worktree']) / 'reports/model.txt').read_text(), 'mock-solo')
        self.assertEqual(self.pool('stop', '--main-pid', main.pid), {'stopped': [data['pool_id']]})
        self.wait_for(lambda: not self.live(data['pool_dir']))
        for name in ('env', 'gateway.env'):
            self.assertFalse((self.conf / name).exists(), name)

    def test_a_pool_without_named_servers_uses_every_registered_one(self):
        self.register('alpha', 'mock-alpha', '--max-parallel', '3')
        self.register('beta', 'mock-beta', '--max-parallel', '1')
        main = self.sleeper()
        data = self.pool('start', '-C', self.repo, '--main-pid', main.pid, '-w', '4')
        self.assertEqual(sorted(w['backend'] for w in data['workers']), ['alpha', 'alpha', 'alpha', 'beta'])
        self.pool('stop', '--main-pid', main.pid)
        # The pool-backends file and -B keep their meaning.
        (self.conf / 'pool-backends').write_text('beta\n')
        other = self.sleeper()
        data = self.pool('start', '-C', self.repo, '--main-pid', other.pid, '-w', '2')
        self.assertEqual([w['backend'] for w in data['workers']], ['beta', 'beta'])
        self.pool('stop', '--main-pid', other.pid)
        third = self.sleeper()
        data = self.pool('start', '-C', self.repo, '--main-pid', third.pid, '-w', '2', '-B', 'alpha')
        self.assertEqual([w['backend'] for w in data['workers']], ['alpha', 'alpha'])

    def test_three_workers_and_three_tasks_at_once_by_default(self):
        self.register('solo', 'mock-solo')
        main = self.sleeper()
        data = self.pool('start', '-C', self.repo, '--main-pid', main.pid)
        self.assertEqual(len(data['workers']), 3)
        self.pool('stop', '--main-pid', main.pid)
        # More workers may be asked for, but a project still runs three tasks at a time.
        other = self.sleeper()
        data = self.pool('start', '-C', self.repo, '--main-pid', other.pid, '-w', '4')
        self.assertEqual(len(data['workers']), 4)
        tasks = [self.call(data['task_command'], 'submit', self.spec(sleep=1.5)).stdout.strip() for _ in range(4)]
        busiest, states, deadline = 0, [], time.monotonic() + 20
        while time.monotonic() < deadline:
            states = [json.loads((Path(data['state_dir']) / task / 'state.json').read_text())['state'] for task in tasks]
            busiest = max(busiest, sum(state in ('running', 'verifying') for state in states))
            if all(state not in ('queued', 'running', 'verifying') for state in states):
                break
            time.sleep(0.05)
        self.assertEqual(states, ['succeeded'] * 4)
        self.assertEqual(busiest, 3)

    def test_more_servers_than_workers_keeps_the_heaviest_servers(self):
        for name, weight in (('four', 3), ('one', 1), ('three', 2), ('two', 4)):
            self.register(name, 'mock-' + name, '--max-parallel', str(weight))

        def servers(*args):
            main = self.sleeper()
            data = self.pool('start', '-C', self.repo, '--main-pid', main.pid, *args)
            self.pool('stop', '--main-pid', main.pid)
            return [w['backend'] for w in data['workers']]

        # Four registered servers and the default three workers: the lightest server is left out, the others keep their listed order.
        self.assertEqual(servers(), ['four', 'three', 'two'])
        self.assertEqual(servers('-w', '2'), ['four', 'two'])
        self.assertEqual(servers('-w', '1'), ['two'])
        # With enough workers every server is used, as before.
        self.assertEqual(sorted(servers('-w', '4')), ['four', 'one', 'three', 'two'])
        # Weights in the pool-backends file decide in the same way; among equal weights the servers listed first stay.
        (self.conf / 'pool-backends').write_text('one:5, two:1, three:3, four:2\n')
        self.assertEqual(servers(), ['one', 'three', 'four'])
        (self.conf / 'pool-backends').write_text('one:2 two:2 three:2 four:2\n')
        self.assertEqual(servers('-w', '2'), ['one', 'two'])
        # Servers named for this one pool are never dropped.
        main = self.sleeper()
        r = self.pool('start', '-C', self.repo, '--main-pid', main.pid, '-w', '3', '-B', 'one,two,three,four', code=2)
        self.assertIn('increase workers', r.stderr)

    def test_nothing_registered_is_reported_with_the_command_to_run(self):
        self.assertEqual(json.loads(self.call(BIN / 'llm-backend', 'list').stdout), [])
        main = self.sleeper()
        r = self.pool('start', '-C', self.repo, '--main-pid', main.pid, code=2)
        self.assertIn('llm-backend add', r.stderr)
        self.assertNotIn('install.sh', r.stderr)
        self.assertNotIn('Traceback', r.stderr)
        self.assertEqual(list((self.root / 'pools').glob('p-*')), [])
        self.assertIn('llm-backend add', self.worker(code=2).stderr)
        r = self.call(DOCTOR, code=1)
        self.assertIn('llm-backend add', r.stdout)
        self.assertNotIn('install.sh', r.stdout + r.stderr)

    def test_a_worker_started_without_a_server_name_takes_the_only_or_the_chosen_one(self):
        self.register('solo', 'mock-solo')
        record = self.worker()
        self.assertEqual((record['model'], record['url']), ('mock-solo', 'https://solo.invalid'))
        self.register('second', 'mock-second')
        r = self.worker(code=2)
        self.assertIn('llm-backend default', r.stderr)
        self.call(BIN / 'llm-backend', 'default', 'second')
        self.assertEqual(self.worker()['model'], 'mock-second')
        self.assertEqual(self.worker('-B', 'solo')['model'], 'mock-solo')

    def test_worker_prompts_come_from_the_plugin_unless_the_settings_folder_has_its_own(self):
        self.register('solo', 'mock-solo')
        record = self.worker(env=dict(self.env, LLM_WORKER_ROLE='reviewer'))
        prompt = record['prompt']
        role = (PLUGIN / 'prompts/role-reviewer.md.tmpl').read_text().strip()
        self.assertTrue(prompt.startswith('Active worker: '), prompt[:80])
        self.assertIn('Backend: solo. Model: mock-solo.', prompt)
        self.assertIn(self.rendered('mock-solo'), prompt)
        self.assertIn(role, prompt)
        self.assertLess(prompt.index('# Delegated worker agent'), prompt.index(role))
        self.assertNotIn('${', prompt)
        (self.conf / 'roles').mkdir()
        (self.conf / 'roles/role-reviewer.md').write_text('CUSTOM ROLE TEXT\n')
        (self.conf / 'worker.md').write_text('CUSTOM BASE TEXT\n')
        prompt = self.worker(env=dict(self.env, LLM_WORKER_ROLE='reviewer'))['prompt']
        self.assertIn('CUSTOM BASE TEXT', prompt)
        self.assertIn('CUSTOM ROLE TEXT', prompt)
        self.assertNotIn('# Delegated worker agent', prompt)
        self.assertNotIn(role, prompt)

    def test_doctor_passes_with_one_registered_server(self):
        self.register('solo', 'mock-solo')
        (self.mock / 'claude').write_text(SPY)
        r = self.call(DOCTOR)
        self.assertNotIn('[FAIL]', r.stdout)
        self.assertRegex(r.stdout, r'\[OK\] backend registry: 1 server')
        for flag in ('--name', '--settings', '--tools', '--append-system-prompt'):
            self.assertIn('[OK] Claude ' + flag, r.stdout)
        for word in ('install.sh', 'claude-duo', 'tmux', 'project templates', 'shell.sh', '--setup-path', '--disallowedTools', '--system-prompt-snapshot'):
            self.assertNotIn(word, r.stdout + r.stderr, word)

    def test_default_settings_folder_is_created_by_the_first_registration(self):
        env = {k: v for k, v in self.env.items() if k != 'LLM_WORKER_CONF_DIR'}
        self.call(BIN / 'llm-backend', 'add', 'solo', '--url', 'https://solo.invalid', '--model', 'mock-solo', env=env)
        saved = self.root / 'home/.config/local-worker/backends/solo.json'
        self.assertTrue(saved.is_file())
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.assertEqual([s['name'] for s in json.loads(self.call(BIN / 'llm-backend', 'list', env=env).stdout)], ['solo'])


class Installed(Launch):
    """The layout an install script left behind keeps working as before."""

    def test_default_server_and_plugin_prompts(self):
        self.register('extra', 'mock-extra')
        record = self.worker()
        self.assertEqual((record['model'], record['url']), ('mock-default', 'http://gateway.invalid'))
        self.assertIn('Backend: default. Model: mock-default.', record['prompt'])
        self.assertIn(self.rendered('mock-default'), record['prompt'])
        main = self.sleeper()
        data = self.pool('start', '-C', self.repo, '--main-pid', main.pid, '-w', '2')
        self.assertEqual([w['backend'] for w in data['workers']], ['default', 'default'])

    def test_settings_file_raises_the_limit_of_three(self):
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        main = self.sleeper()
        self.assertEqual(len(self.pool('start', '-C', self.repo, '--main-pid', main.pid)['workers']), 3)
        self.pool('stop', '--main-pid', main.pid)
        with (conf / 'env').open('a') as out:
            out.write('export LLM_PROJECT_PARALLEL=5\n')
        other = self.sleeper()
        self.assertEqual(len(self.pool('start', '-C', self.repo, '--main-pid', other.pid)['workers']), 5)

    def test_missing_profile_and_missing_model_fail_without_install_wording(self):
        r = self.worker('-P', 'ghost', code=2)
        self.assertIn('env.ghost', r.stderr)
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        (conf / 'env').write_text((conf / 'gateway.env').read_text())
        self.worker(code=2)

    def test_doctor_still_checks_the_installed_files(self):
        (self.mock / 'claude').write_text(SPY)
        r = self.call(DOCTOR)
        self.assertNotIn('[FAIL]', r.stdout)
        self.assertIn('[OK] shared gateway', r.stdout)
        self.assertIn('[OK] selected backend/model: default / mock-default', r.stdout)
        self.assertNotIn('install.sh', r.stdout + r.stderr)

    def test_move_checks_the_pool_before_it_creates_the_lock_file(self):
        self.register('extra', 'mock-extra')
        stray = self.root / 'pools/p-stray'
        stray.mkdir(parents=True)
        r = self.pool('move', '--from', 'default', '--to', 'extra', '--pool', 'p-stray', code=2)
        self.assertNotIn('Traceback', r.stderr)
        self.assertEqual(list(stray.iterdir()), [])

    def test_no_installer_or_lab_wording_in_the_commands(self):
        files = [p for folder in (PLUGIN / 'libexec', PLUGIN / 'bin') for p in sorted(folder.iterdir()) if p.is_file()]
        self.assertGreater(len(files), 10)
        for path in files:
            for number, line in enumerate(path.read_text().splitlines(), 1):
                for word in ('install.sh', 'claude-duo', '--manual', 'kit_dir', 'templates/project', 'shell.sh', '--setup-path', 'deepseek-v', 'qwen3'):
                    self.assertNotIn(word, line.lower(), path.name + ':' + str(number))
