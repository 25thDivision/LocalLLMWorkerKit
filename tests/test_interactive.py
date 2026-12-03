"""Named manual sessions and explicit permissions without Claude mains or tmux."""
import json
import os
from pathlib import Path
import sys
import unittest
from pool_fixture import BIN, PoolFixture
MOCK = r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
tool, args = Path(sys.argv[0]).name, sys.argv[1:]
with Path(os.environ['INTERACTIVE_CALLS']).open('a') as out:
    out.write(json.dumps(dict(tool=tool, args=args, env={k: os.environ.get(k) for k in ('LLM_WORKER_PROFILE',)})) + '\n')
'''


class InteractiveSessions(PoolFixture):
    def setUp(self):
        super().setUp()
        (self.mock / 'claude').write_text(MOCK)
        (self.mock / 'claude').chmod(0o755)
        self.env['INTERACTIVE_CALLS'] = str(self.root / 'calls.jsonl')
        self.projects = [self.root / 'one', self.root / 'two']
        for project in self.projects:
            project.mkdir()

    def records(self, tool='claude'):
        return [x['args'] for x in map(json.loads, (self.root / 'calls.jsonl').read_text().splitlines())
                if x['tool'] == tool]

    def test_explicit_names_match_prompts_and_defaults_do_not_collide(self):
        self.call(BIN / 'llm-worker', '-n', 'llm-worker-검토 v2', '-p', 'fixture')
        args = self.records()[-1]
        self.assertEqual(args.count('--name'), 1)
        self.assertEqual(args[args.index('--name') + 1], 'llm-worker-검토 v2')
        self.assertIn('Active worker: llm-worker-검토 v2.', args[args.index('--append-system-prompt') + 1])
        for _ in range(2):
            self.call(BIN / 'llm-worker', '-p', 'fixture')
        records = self.records()[-2:]
        self.assertNotEqual(*[x[x.index('--name') + 1] for x in records])

    def test_manual_explicit_permissions_do_not_modify_configuration(self):
        before = {p.name: p.read_bytes() for p in Path(self.env['LLM_WORKER_CONF_DIR']).glob('env*')}
        self.call(BIN / 'llm-worker', '--permission-profile', 'workspace',
                  '--read-path', str(self.projects[1]), '-p', 'fixture', cwd=self.projects[0])
        args = self.records()[-1]
        settings = json.loads(args[args.index('--settings') + 1])
        policy = settings['permissions']
        self.assertIn('Bash', policy['allow'])
        self.assertEqual(policy['defaultMode'], 'dontAsk')
        prefix = '//' + str(self.projects[0]).lstrip('/')
        self.assertIn('Edit(' + prefix + '/**)', policy['allow'])
        self.assertNotIn('Edit(' + prefix + '/**)', policy['deny'])
        self.assertEqual(before, {p.name: p.read_bytes() for p in Path(self.env['LLM_WORKER_CONF_DIR']).glob('env*')})
        self.assertFalse(list(self.projects[0].iterdir()))
        self.call(BIN / 'llm-worker', '-p', 'fixture', cwd=self.projects[0])
        args = self.records()[-1]
        self.assertNotIn('permissions', json.loads(args[args.index('--settings') + 1]))
        self.call(BIN / 'llm-worker', '--read-path', str(self.projects[1]), code=2)

    def test_manual_profile_reaches_child_tools(self):
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        (conf / 'env.impl').write_text((conf / 'env').read_text())
        (conf / 'env.impl').chmod(0o600)
        self.call(BIN / 'llm-worker', '-P', 'impl', '-p', 'fixture')
        record = json.loads((self.root / 'calls.jsonl').read_text().splitlines()[-1])
        self.assertEqual(record['env']['LLM_WORKER_PROFILE'], 'impl')

    def test_managed_session_identity_and_permissions_cannot_be_overridden(self):
        for args in (['-n', 'other'], ['--name=other'], ['--permission-profile', 'workspace']):
            self.call(BIN / 'llm-worker', *args, env=dict(self.env, LLM_TASK_MANAGED='1'), code=2)
        self.assertFalse((self.root / 'calls.jsonl').exists())


if __name__ == '__main__':
    unittest.main()
