"""The plugin carries no compute-job feature: no files, no role, no spec field, no prompt wording."""
import json
import os
from pathlib import Path
import re
from pool_fixture import BIN, KIT, PLUGIN, PoolFixture

GENERAL = ['researcher', 'planner', 'implementer', 'test-author', 'runner', 'analyst', 'reviewer']
RECORDER = "#!/usr/bin/env python3\nimport json,os,sys\nfrom pathlib import Path\nprompt=sys.argv[sys.argv.index('-p')+1]\nPath(os.environ['PROMPT_OUT']).write_text(prompt)\np=Path('reports');p.mkdir(exist_ok=True)\n(p/'model.txt').write_text(os.environ['ANTHROPIC_MODEL'])\nprint(json.dumps({'is_error':False,'result':'done'}))\n"


class NoCompute(PoolFixture):

    def write_spec(self, **values):
        spec = dict(purpose='no compute', repository=str(self.repo), instructions='{}', role='implementer', allowed_paths=['reports/'], verify=['test -s reports/model.txt'], timeout=8, verify_timeout=2)
        spec.update(values)
        path = self.root / ('spec-' + str(len(list(self.root.glob('spec-*.json')))) + '.json')
        path.write_text(json.dumps(spec))
        return path

    def test_compute_files_are_gone(self):
        for name in ('libexec/_worker_compute.py', 'libexec/worker-compute-job', 'prompts/role-compute-runner.md.tmpl'):
            self.assertFalse((PLUGIN / name).exists(), name)
        self.assertEqual(sorted(p.name for p in (PLUGIN / 'bin').iterdir()), ['llm-backend', 'llm-probe', 'llm-worker', 'worker-task'])

    def test_no_compute_wording_is_left(self):
        # "compute host" is SSH guidance that stays; "compute_job" stays only where worker-task refuses the field.
        here = Path(__file__).resolve()
        files = [p for folder in (PLUGIN, KIT / 'tests') for p in sorted(folder.rglob('*')) if p.is_file() and p.resolve() != here and '__pycache__' not in p.parts]
        self.assertGreater(len(files), 20)
        for path in files:
            text = path.read_text()
            if path == PLUGIN / 'libexec/worker-task':
                text = text.replace('compute_job', '')
            text = re.sub(r'compute\s+host', '', text)
            for number, line in enumerate(text.splitlines(), 1):
                self.assertNotRegex(line.lower(), 'compute', str(path.relative_to(KIT)) + ':' + str(number))

    def test_submit_refuses_the_compute_role_and_field(self):
        job = dict(transport='local', cwd='@worktree', command=['true'])
        for values, message in ((dict(role='compute-runner'), 'invalid role'), (dict(compute_job=job), 'compute_job'), (dict(role='runner', compute_job=job), 'compute_job')):
            r = self.call(BIN / 'worker-task', 'submit', self.write_spec(**values), code=2)
            self.assertIn(message, r.stderr, values)
            self.assertNotIn('Traceback', r.stderr)
        self.assertEqual(list(self.legacy.glob('t-*')), [])
        # A null field is the same as an absent one.
        task = self.call(BIN / 'worker-task', 'submit', self.write_spec(compute_job=None)).stdout.strip()
        self.assertRegex(task, '^t-[a-f0-9]{32}$')

    def test_task_records_and_worker_prompt_carry_no_compute_entries(self):
        (self.mock / 'claude').write_text(RECORDER)
        prompt_out = self.root / 'prompt.txt'
        env = dict(self.env, PROMPT_OUT=str(prompt_out))
        task = self.call(BIN / 'worker-task', 'submit', self.write_spec(), env=env).stdout.strip()
        folder = self.legacy / task
        spec = json.loads((folder / 'spec.json').read_text())
        queued = json.loads((folder / 'state.json').read_text())
        result = json.loads(self.call(BIN / 'worker-task', 'run', task, env=env).stdout)
        self.assertEqual((result['state'], result['verification_valid'], result['artifacts_complete']), ('succeeded', True, True), result)
        for name, record in (('spec', spec), ('queued', queued), ('result', result)):
            self.assertEqual([k for k in record if 'compute' in k], [], name)
        prompt = prompt_out.read_text()
        self.assertIn('Managed task ' + task, prompt)
        self.assertIn('Verification: ', prompt)
        self.assertNotIn('compute executor', prompt)
        self.assertNotIn('compute result', prompt)
        self.assertTrue(prompt.endswith('\n\n{}'), prompt[-80:])

    def test_default_server_lists_one_model_with_the_general_roles(self):
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        (conf / 'env.qwen').write_text("export LLM_MODEL=mock-other\nexport LLM_CONTEXT_WINDOW=1000\n")
        (conf / 'env.qwen').chmod(0o600)
        servers = json.loads(self.call(BIN / 'llm-backend', 'list').stdout)
        self.assertEqual([s['name'] for s in servers], ['default'])
        self.assertEqual(servers[0]['models'], [{'id': 'mock-default', 'context': 262144, 'roles': GENERAL}])

    def test_registration_refuses_the_compute_role(self):
        r = self.call(BIN / 'llm-backend', 'add', 'extra', '--url', 'https://extra.invalid', '--model', 'mock-extra', '--roles', 'compute-runner', code=1)
        self.assertNotIn('Traceback', r.stderr)
        self.assertFalse((Path(self.env['LLM_WORKER_CONF_DIR']) / 'backends/extra.json').exists())
        self.call(BIN / 'llm-backend', 'add', 'extra', '--url', 'https://extra.invalid', '--model', 'mock-extra', '--roles', 'runner,reviewer')

    def test_worker_refuses_the_compute_role(self):
        r = self.call(BIN / 'llm-worker', '-p', '{}', env=dict(self.env, LLM_WORKER_ROLE='compute-runner'), code=2)
        self.assertIn('invalid worker role', r.stderr)
        self.assertFalse((self.root / 'called').exists())
        # A runtime COMPUTE_* variable is no longer carried past the settings file.
        (self.mock / 'claude').write_text("#!/usr/bin/env python3\nimport os\nprint(os.environ.get('COMPUTE_HOST', '<unset>'))\n")
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        with (conf / 'env').open('a') as out:
            out.write("export COMPUTE_HOST=from-file\n")
        r = self.call(BIN / 'llm-worker', '-p', '{}', env=dict(self.env, COMPUTE_HOST='from-runtime'))
        self.assertEqual(r.stdout.strip(), 'from-file')
