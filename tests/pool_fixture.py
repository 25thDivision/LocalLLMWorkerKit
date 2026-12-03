"""Shared offline fixture: settings folder, Git project, mock claude and stand-in mains; no model/server required."""
import json
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import sys
KIT = Path(__file__).resolve().parents[1]
PLUGIN = KIT / 'plugins/local-worker'
BIN = PLUGIN / 'bin'
sys.path.insert(0, str(PLUGIN / 'libexec'))
from _worker_pool import alive, stop
MOCK = "#!/usr/bin/env python3\nimport json,os,sys,time\nfrom pathlib import Path\nif '--version' in sys.argv:print('2.1.314');raise SystemExit(0)\nif '--help' in sys.argv:print('--name --settings --tools --append-system-prompt --disallowedTools --system-prompt-snapshot');raise SystemExit(0)\nPath(os.environ['CALL_MARKER']).touch()\nassert '--dangerously-skip-permissions' not in sys.argv\nprompt=sys.argv[sys.argv.index('-p')+1]\nargs=json.loads(prompt.rsplit('\\n\\n',1)[1])\np=Path('reports');p.mkdir(exist_ok=True)\n(p/'model.txt').write_text(os.environ['ANTHROPIC_MODEL'])\ntime.sleep(args.get('sleep',0))\nprint(json.dumps({'is_error':False,'result':'done'}))\n"

class PoolFixture(unittest.TestCase):
    # True: the settings folder an install script leaves; its env and gateway.env files are the 'default' server.
    # False: no settings folder at all until llm-backend writes one.
    INSTALLED = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'project'
        self.repo.mkdir()
        (self.repo / 'source.txt').write_text('base')
        self.mock = self.root / 'mock'
        self.mock.mkdir()
        (self.mock / 'claude').write_text(MOCK)
        (self.mock / 'claude').chmod(493)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('LLM_', 'DEEPSEEK_', 'CLAUDE_', 'GIT_', 'ANTHROPIC_'))}
        self.env.update(HOME=str(self.root / 'home'), PATH=str(self.mock) + os.pathsep + os.environ['PATH'], LLM_WORKER_CONF_DIR=str(self.root / 'conf'), XDG_STATE_HOME=str(self.root / 'state'), LLM_POOL_HOME=str(self.root / 'pools'), CALL_MARKER=str(self.root / 'called'), PYTHONDONTWRITEBYTECODE='1', LLM_WORKER_RELEASE_URL='')
        # An empty release address turns the published-version check off, so no test reaches the network.
        # Where worker-task keeps tasks when no pool and no explicit state directory applies.
        self.legacy = self.root / 'state/local-worker/tasks'
        conf = self.root / 'conf'
        if self.INSTALLED:
            conf.mkdir()
            # The two files the default server is read from; a real setup registers servers with llm-backend.
            (conf / 'gateway.env').write_text("export LLM_BASE_URL=http://gateway.invalid\nexport LLM_AUTH_MODE=none\nexport LLM_API_KEY=''\n")
            (conf / 'env').write_text((conf / 'gateway.env').read_text() + "export LLM_MODEL=mock-default\nexport LLM_CONTEXT_WINDOW=262144\nexport LLM_DISABLE_BETAS=1\nexport LLM_DISABLE_PROMPT_CACHING=0\nexport WORKER_NAME=llm-worker\nexport WORKER_ROLE=''\n")
            for path in conf.iterdir():
                path.chmod(384)
        self.call('git', 'init', '-q', cwd=self.repo)
        self.call('git', 'add', 'source.txt', cwd=self.repo)
        self.call('git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@local', 'commit', '-qm', 'base', cwd=self.repo)
        self.children = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        folders = list((self.root / 'pools').glob('p-*'))
        with patch.dict(os.environ, self.env, clear=True):
            for folder in folders:
                try:
                    stop(folder)
                except (OSError, ValueError, KeyError):
                    pass
        for p in self.children:
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                p.communicate(timeout=8)
            except subprocess.TimeoutExpired:
                p.kill()
                p.communicate(timeout=4)
        deadline = time.monotonic() + 8
        while any(self.live(folder) for folder in folders) and time.monotonic() < deadline:
            time.sleep(0.1)
        for folder in folders:
            for pid in self.live(folder):
                os.kill(pid, signal.SIGKILL)

    def call(self, *args, cwd=KIT, env=None, code=0):
        r = subprocess.run(list(map(str, args)), cwd=cwd, env=env or self.env, capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        return r

    def add(self, name, model):
        env = dict(self.env, TEST_PRIVATE_KEY='private-' + name + '-secret-123456')
        return self.call(BIN / 'llm-backend', 'add', name, '--url', 'https://' + name + '.invalid', '--model', model, '--auth', 'api_key', '--key-env', 'TEST_PRIVATE_KEY', env=env)

    def register(self, name, model, *options):
        """A keyless server registration, the only setup a plugin user performs."""
        return self.call(BIN / 'llm-backend', 'add', name, '--url', 'https://' + name + '.invalid', '--model', model, *options)

    def spec(self, backend=None, **extra):
        spec = dict(purpose='pool fixture', repository=str(self.repo), instructions=json.dumps(extra), role='implementer', allowed_paths=['reports/'], verify=['test -s reports/model.txt'], timeout=8, verify_timeout=2)
        if backend:
            spec['backend'] = backend
        path = self.root / ('spec-' + str(time.monotonic_ns()) + '.json')
        path.write_text(json.dumps(spec))
        return path

    def process(self, command, **kwargs):
        """A background process in its own group, ended with its descendants at cleanup."""
        p = subprocess.Popen(list(map(str, command)), env=kwargs.pop('env', self.env), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True, **kwargs)
        self.children.append(p)
        return p

    def sleeper(self):
        """A live process that stands in for a running main session."""
        return self.process(['sleep', '60'])

    def live(self, folder):
        """PIDs of this pool's workers that are still running."""
        pids = []
        for path in (Path(folder) / 'workers').glob('w-*.json'):
            who = json.loads(path.read_text()).get('process')
            if alive(who):
                pids.append(who['pid'])
        return pids

    def wait_for(self, check, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if check():
                return
            time.sleep(0.1)
        self.assertTrue(check(), 'condition not met within ' + str(timeout) + ' seconds')
