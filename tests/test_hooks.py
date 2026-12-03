"""Plugin hooks: block a second main while this session's pool lives, stop the pool at session end, ask after /clear."""
import json
import os
from pathlib import Path
import re
import select
import subprocess
import sys
from pool_fixture import BIN, PLUGIN, PoolFixture
from _worker_pool import identity

HOOKS = PLUGIN / 'hooks/hooks.json'
# A stand-in for a running session: a process named after its client (claude by default) that runs what it is told, as its child.
SESSION = "#!" + sys.executable + "\nimport json,subprocess,sys\nfor line in sys.stdin:\n    job=json.loads(line)\n    r=subprocess.run(job['argv'],input=job['input'],capture_output=True,text=True,env=job['env'],cwd=job['cwd'])\n    print(json.dumps({'code':r.returncode,'out':r.stdout,'err':r.stderr}),flush=True)\n"
DENIED_COMMANDS = ['claude', 'claude -p hi', 'cd /tmp && claude --resume', 'FOO=1 claude -p x', '/usr/local/bin/claude -p x', 'nohup claude -p x &', 'env A=1 claude', 'exec claude', 'timeout 60 claude -p x', "bash -c 'claude -p x'", 'echo hi | claude -p', 'echo $(claude -p x)', 'ls\nclaude -p x', 'true; claude']
PASSED_COMMANDS = ['ls -la', 'grep -rn claude .', 'ls ~/.claude', 'cat claude.md', 'git log --grep=claude', 'echo claude', 'echo "run claude later"', 'git commit -m "claude"', 'which claude', 'cd ~/claude-local-worker-kit && ls', 'llm-worker pool show', 'worker-task status t-0123']


class Session:

    def __init__(self, fixture, name, program='claude'):
        folder = fixture.root / name
        folder.mkdir()
        (folder / program).write_text(SESSION)
        (folder / program).chmod(0o755)
        self.fixture = fixture
        self.process = subprocess.Popen([str(folder / program)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, env=fixture.env, start_new_session=True)
        fixture.children.append(self.process)
        self.pid = self.process.pid

    def run(self, argv, text='', env=None, cwd=None):
        job = dict(argv=list(map(str, argv)), input=text, env=env or self.fixture.env, cwd=str(cwd or self.fixture.repo))
        self.process.stdin.write(json.dumps(job) + '\n')
        self.process.stdin.flush()
        ready, _, _ = select.select([self.process.stdout], [], [], 30)
        self.fixture.assertTrue(ready, 'no answer within 30 seconds: ' + ' '.join(job['argv']))
        return json.loads(self.process.stdout.readline())


class Hooks(PoolFixture):

    def setUp(self):
        super().setUp()
        self.config = json.loads(HOOKS.read_text())['hooks']
        self.main = Session(self, 'main session')

    def start(self, session, *args):
        r = session.run([BIN / 'llm-worker', 'pool', 'start', '-C', self.repo, '-w', '1', *args])
        self.assertEqual(r['code'], 0, r)
        data = json.loads(r['out'])
        self.assertEqual(data['main_process'], identity(session.pid))
        return data

    def hook(self, event, payload, session=None, env=None):
        """Run the commands hooks.json declares for this event the way Claude Code would; one result per command."""
        key = payload.get('tool_name') or payload.get('source') or payload.get('reason')
        env = dict(env or self.env, CLAUDE_PLUGIN_ROOT=str(PLUGIN), CLAUDE_PROJECT_DIR=str(self.repo))
        results = []
        for group in self.config.get(event, []):
            matcher = group.get('matcher', '')
            if matcher not in ('', '*') and key not in [m.strip() for m in re.split('[|,]', matcher)]:
                continue
            for entry in group['hooks']:
                argv = ['bash', '-c', entry['command']]
                text = json.dumps(dict(payload, hook_event_name=event, cwd=str(self.repo), transcript_path=str(self.root / 'transcript.jsonl')))
                if session:
                    results.append(session.run(argv, text, env))
                else:
                    r = subprocess.run(argv, input=text, capture_output=True, text=True, env=env, cwd=self.repo, timeout=30)
                    results.append({'code': r.returncode, 'out': r.stdout, 'err': r.stderr})
        return results

    def tool(self, name, session=None, env=None, **tool_input):
        results = self.hook('PreToolUse', dict(session_id='sess-1', tool_name=name, tool_input=tool_input, tool_use_id='toolu_1', permission_mode='default'), session, env)
        self.assertEqual(len(results), 1, name)
        self.assertEqual(results[0]['code'], 0, results[0])
        return results[0]['out']

    def assertDenied(self, out, label):
        data = json.loads(out)
        decision = data['hookSpecificOutput']
        self.assertEqual((decision['hookEventName'], decision['permissionDecision']), ('PreToolUse', 'deny'), label)
        self.assertIn('local-worker', decision['permissionDecisionReason'], label)

    def no_python(self):
        """An environment whose python3 only leaves a mark, to show a hook ended in the shell."""
        folder = self.root / 'nopython'
        folder.mkdir(exist_ok=True)
        (folder / 'python3').write_text('#!/bin/bash\ntouch "$PY_MARK"\nexit 0\n')
        (folder / 'python3').chmod(0o755)
        self.mark = self.root / 'python-was-called'
        return dict(self.env, PATH=str(folder) + os.pathsep + self.env['PATH'], PY_MARK=str(self.mark))

    def test_hook_file_declares_three_events(self):
        self.assertEqual(sorted(self.config), ['PreToolUse', 'SessionEnd', 'SessionStart'])
        (pre,), (begin,), (end,) = self.config['PreToolUse'], self.config['SessionStart'], self.config['SessionEnd']
        self.assertEqual(sorted(pre['matcher'].split('|')), ['Agent', 'Bash', 'Task', 'TeamCreate', 'Workflow'])
        self.assertEqual(begin['matcher'], 'clear')
        self.assertIn(end.get('matcher', ''), ('', '*'))
        for group in (pre, begin, end):
            (entry,) = group['hooks']
            self.assertEqual(entry['type'], 'command')
            self.assertTrue(entry['command'].startswith('"${CLAUDE_PLUGIN_ROOT}/hooks/'), entry['command'])
            self.assertNotIn('args', entry)
        # Codex reads this file too and allows a session-end hook three seconds at most.
        self.assertTrue(1 <= end['hooks'][0]['timeout'] <= 3)

    def test_a_second_main_and_team_tools_are_blocked_while_the_pool_lives(self):
        self.start(self.main)
        for command in DENIED_COMMANDS:
            self.assertDenied(self.tool('Bash', self.main, command=command), command)
        for command in PASSED_COMMANDS:
            self.assertEqual(self.tool('Bash', self.main, command=command), '', command)
        for name in ('Workflow', 'TeamCreate'):
            self.assertDenied(self.tool(name, self.main), name)
        # Selective mode leaves native agents to the guidance.
        for name in ('Agent', 'Task'):
            self.assertEqual(self.tool(name, self.main, prompt='review this', subagent_type='general-purpose'), '', name)
        # A subagent of this session is held to the same rules.
        payload = dict(session_id='sess-1', tool_name='Bash', tool_input={'command': 'claude -p x'}, agent_id='agent-1', agent_type='Explore')
        (r,) = self.hook('PreToolUse', payload, self.main)
        self.assertDenied(r['out'], 'subagent')

    def test_native_agents_off_also_blocks_agent_and_task(self):
        self.start(self.main, '--native-agents', 'off')
        for name in ('Agent', 'Task'):
            self.assertDenied(self.tool(name, self.main, prompt='review this'), name)
        self.assertEqual(self.tool('Bash', self.main, command='ls'), '')

    def test_sessions_without_a_live_pool_end_in_the_shell(self):
        env = self.no_python()
        calls = [('Bash', dict(command='claude -p x')), ('Workflow', {}), ('Agent', dict(prompt='x'))]
        # No pool at all, then a pool that belongs to another session.
        for name, tool_input in calls:
            self.assertEqual(self.tool(name, self.main, env, **tool_input), '', name)
        other = Session(self, 'other session')
        data = self.start(other, '--native-agents', 'off')
        for name, tool_input in calls:
            self.assertEqual(self.tool(name, self.main, env, **tool_input), '', name)
        # Worker sessions and launcher-managed mains are left alone even under a session that owns a pool.
        for marker in ('LLM_TASK_MANAGED', 'LLM_MAIN_MANAGED_DELEGATION'):
            for name, tool_input in calls:
                self.assertEqual(self.tool(name, other, dict(env, **{marker: '1'}), **tool_input), '', marker)
        # A stopped pool no longer blocks.
        self.assertEqual(other.run([BIN / 'llm-worker', 'pool', 'stop'])['code'], 0)
        self.assertTrue((Path(data['pool_dir']) / 'STOP').exists())
        for name, tool_input in calls:
            self.assertEqual(self.tool(name, other, env, **tool_input), '', name)
        # No claude ancestor at all.
        self.assertEqual(self.tool('Bash', None, env, command='claude -p x'), '')
        self.assertFalse(self.mark.exists(), 'python3 was started for a session without a live pool')

    def test_errors_let_the_tool_call_through(self):
        data = self.start(self.main)
        env = dict(self.env, CLAUDE_PLUGIN_ROOT=str(PLUGIN))
        command = self.config['PreToolUse'][0]['hooks'][0]['command']
        for text in ('', 'not json', '[]', '{"tool_name": "Bash"}', '{"tool_name": "Bash", "tool_input": {"command": 7}}'):
            r = self.main.run(['bash', '-c', command], text, env)
            self.assertEqual((r['code'], r['out']), (0, ''), text)
        (Path(data['pool_dir']) / 'pool.json').write_text('{broken')
        self.assertEqual(self.tool('Bash', self.main, command='claude -p x'), '')

    def test_session_end_stops_this_sessions_pool_except_on_clear(self):
        data = self.start(self.main, '--session-id', 'sess-1')
        other = Session(self, 'other session')
        kept = self.start(other, '--session-id', 'sess-2')
        folder = Path(data['pool_dir'])
        (r,) = self.hook('SessionEnd', dict(session_id='sess-1', reason='clear'), self.main)
        self.assertEqual(r['code'], 0, r)
        self.assertFalse((folder / 'STOP').exists())
        self.assertEqual(len(self.live(folder)), 1)
        (r,) = self.hook('SessionEnd', dict(session_id='sess-1', reason='prompt_input_exit'), self.main)
        self.assertEqual(r['code'], 0, r)
        self.assertTrue((folder / 'STOP').exists())
        self.wait_for(lambda: not self.live(folder))
        self.assertFalse((Path(kept['pool_dir']) / 'STOP').exists())
        self.assertEqual(len(self.live(kept['pool_dir'])), 1)
        # Ending again, or ending a session that never had a pool, is quiet.
        for session in (self.main, Session(self, 'third session')):
            (r,) = self.hook('SessionEnd', dict(session_id='sess-9', reason='other'), session)
            self.assertEqual((r['code'], r['out']), (0, ''), r)
        self.assertFalse((Path(kept['pool_dir']) / 'STOP').exists())

    def test_session_end_reasons_and_the_session_id_fallback(self):
        for number, reason in enumerate(('other', 'logout', 'resume')):
            session = Session(self, 'session ' + reason)
            data = self.start(session, '--session-id', 'sess-' + reason)
            # With the process tree gone, the recorded session ID still identifies the pool.
            caller = session if number == 0 else None
            (r,) = self.hook('SessionEnd', dict(session_id='sess-' + reason, reason=reason), caller)
            self.assertEqual(r['code'], 0, r)
            self.assertTrue((Path(data['pool_dir']) / 'STOP').exists(), reason)
        data = self.start(self.main, '--session-id', 'sess-1')
        (r,) = self.hook('SessionEnd', dict(session_id='', reason='other'), None)
        self.assertEqual(r['code'], 0, r)
        self.assertFalse((Path(data['pool_dir']) / 'STOP').exists())
        # Worker sessions and launcher-managed mains never stop a pool.
        for marker in ('LLM_TASK_MANAGED', 'LLM_MAIN_MANAGED_DELEGATION'):
            (r,) = self.hook('SessionEnd', dict(session_id='sess-1', reason='other'), self.main, dict(self.env, **{marker: '1'}))
            self.assertEqual((r['code'], r['out']), (0, ''), marker)
            self.assertFalse((Path(data['pool_dir']) / 'STOP').exists(), marker)

    def test_after_clear_the_main_is_told_to_ask_once(self):
        self.assertEqual(self.hook('SessionStart', dict(session_id='sess-1', source='startup'), self.main), [])
        (r,) = self.hook('SessionStart', dict(session_id='sess-1', source='clear'), self.main)
        self.assertEqual((r['code'], r['out']), (0, ''), r)
        data = self.start(self.main, '--native-agents', 'off')
        (r,) = self.hook('SessionStart', dict(session_id='sess-2', source='clear'), self.main)
        self.assertEqual(r['code'], 0, r)
        answer = json.loads(r['out'])
        self.assertEqual(answer['hookSpecificOutput']['hookEventName'], 'SessionStart')
        context = answer['hookSpecificOutput']['additionalContext']
        for text in (data['pool_id'], data['task_command'], str(PLUGIN / 'prompts/orchestrator.md'), str(PLUGIN / 'bin/llm-worker') + ' pool stop --pool ' + data['pool_id'], 'ask the user once', 'Native delegation mode: off'):
            self.assertIn(text, context)
        self.assertNotIn(str(PLUGIN / 'prompts/native-agents.md'), context)
        message = answer['systemMessage']
        self.assertIn('local-worker', message)
        self.assertNotIn('\n', message)
        self.assertLess(len(message), 160)
        other = Session(self, 'other session')
        self.start(other)
        (r,) = self.hook('SessionStart', dict(session_id='sess-3', source='clear'), other)
        context = json.loads(r['out'])['hookSpecificOutput']['additionalContext']
        self.assertIn('Native delegation mode: selective', context)
        self.assertIn(str(PLUGIN / 'prompts/native-agents.md'), context)
        (r,) = self.hook('SessionStart', dict(session_id='sess-3', source='clear'), other, dict(self.env, LLM_TASK_MANAGED='1'))
        self.assertEqual((r['code'], r['out']), (0, ''), r)
