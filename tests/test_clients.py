"""The same plugin under Claude Code, Codex and agy: finding the session process, the hooks each client reads, and the Codex sandbox."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from pool_fixture import BIN, PLUGIN, PoolFixture
from test_hooks import Session
import unittest
from unittest.mock import patch
import _worker_pool
from _worker_pool import identity

CHECK = PLUGIN / 'libexec/skill-check'
SHARED_HOOKS = PLUGIN / 'hooks/hooks.json'
AGY_HOOKS = PLUGIN / 'hooks.json'
CLIENTS = ('claude', 'codex', 'agy')
DENIED = ['claude -p x', 'codex exec x', 'agy -p x', 'cd /tmp && codex', 'env A=1 agy --continue', '/usr/local/bin/codex resume --last', "bash -c 'agy -p x'"]
PASSED = ['ls -la', 'which codex', 'echo agy', 'ls ~/.codex', 'cat agy.md', 'git log --grep=codex']
# Runs a command with no session process above it: the grandchild outlives its parent and is adopted by init.
ORPHAN = "import json,os,subprocess,sys\nout=sys.argv[1]\nif os.fork():\n    os._exit(0)\nos.setsid()\nif os.fork():\n    os._exit(0)\nr=subprocess.run(sys.argv[2:],capture_output=True,text=True,stdin=subprocess.DEVNULL)\nopen(out+'.tmp','w').write(json.dumps({'code':r.returncode,'out':r.stdout,'err':r.stderr}))\nos.rename(out+'.tmp',out)\n"


class Clients(PoolFixture):

    def setUp(self):
        super().setUp()
        self.shared = json.loads(SHARED_HOOKS.read_text())['hooks']
        (definition,) = json.loads(AGY_HOOKS.read_text()).values()
        self.agy = definition
        self.sessions = {}

    def session(self, program, label=''):
        key = program + label
        if key not in self.sessions:
            self.sessions[key] = Session(self, key + ' session', program)
        return self.sessions[key]

    def start(self, session, *args):
        r = session.run([BIN / 'llm-worker', 'pool', 'start', '-C', self.repo, '-w', '1', *args])
        self.assertEqual(r['code'], 0, r)
        return json.loads(r['out'])

    def no_python(self):
        folder = self.root / 'nopython'
        folder.mkdir(exist_ok=True)
        (folder / 'python3').write_text('#!/bin/bash\ntouch "$PY_MARK"\nexit 0\n')
        (folder / 'python3').chmod(0o755)
        self.mark = self.root / 'python-was-called'
        return dict(self.env, PATH=str(folder) + os.pathsep + self.env['PATH'], PY_MARK=str(self.mark))

    def orphan(self, *argv):
        """Result of a command that has no claude, codex or agy process among its ancestors."""
        out = self.root / ('orphan-' + str(len(list(self.root.glob('orphan-*')))) + '.json')
        subprocess.run([sys.executable, '-c', ORPHAN, str(out), *map(str, argv)], env=self.env, cwd=self.repo, check=True, timeout=30)
        self.wait_for(out.exists, 30)
        return json.loads(out.read_text())

    def sandboxed(self, session, argv, text='', env=None, cwd=None):
        """Run argv the way a command runs inside the Codex sandbox: under a helper whose process name is codex and whose first argument is codex-linux-sandbox."""
        folder = self.root / 'sandbox helper'
        folder.mkdir(exist_ok=True)
        helper = folder / 'codex'
        if not helper.exists():
            helper.symlink_to(shutil.which('bash'))
        wrapper = 'exec -a codex-linux-sandbox "$0" -c \'"$@"; exit $?\' sh "$@"'
        return session.run(['bash', '-c', wrapper, helper, *argv], text, env, cwd)

    def shared_hook(self, event, payload, session, env=None, cwd=None):
        """Run what hooks/hooks.json declares for this event, the way Claude Code and Codex do (from the session's folder); one result per command."""
        cwd = cwd or self.repo
        key = payload.get('tool_name') or payload.get('source') or payload.get('reason')
        env = dict(env or self.env, CLAUDE_PLUGIN_ROOT=str(PLUGIN), PLUGIN_ROOT=str(PLUGIN))
        results = []
        for group in self.shared.get(event, []):
            matcher = group.get('matcher', '')
            if matcher not in ('', '*') and key not in matcher.split('|'):
                continue
            for entry in group['hooks']:
                text = json.dumps(dict(payload, hook_event_name=event, cwd=str(cwd), transcript_path=None, model='gpt-test'))
                results.append(session.run(['bash', '-c', entry['command']], text, env, cwd))
        return results

    def shared_tool(self, session, name, env=None, cwd=None, **tool_input):
        (r,) = self.shared_hook('PreToolUse', dict(session_id='sess-1', turn_id='turn-1', tool_name=name, tool_use_id='call_1', tool_input=tool_input, permission_mode='default'), session, env, cwd)
        self.assertEqual(r['code'], 0, r)
        return r['out']

    def agy_hook(self, event, payload, session, env=None, raw=None):
        """Run what the plugin's root hooks.json declares for this event, the way agy does: from the plugin folder, without Claude Code's variables."""
        name = payload.get('toolCall', {}).get('name', '')
        results = []
        for item in self.agy.get(event, []):
            if event == 'PreToolUse':
                if not re.fullmatch(item['matcher'], name):
                    continue
                handlers = item['hooks']
            else:
                handlers = [item]
            for entry in handlers:
                text = raw if raw is not None else json.dumps(dict(payload, hookEventName=event, cwd=str(self.repo), conversationId='ec33ebf9-0cba-4100-8142-c61503f6c587', workspacePaths=[str(self.repo)], modelName='gemini-test'))
                results.append(session.run(['bash', '-c', entry['command']], text, env, PLUGIN))
        return results

    def agy_tool(self, session, name, env=None, **args):
        (r,) = self.agy_hook('PreToolUse', dict(toolCall=dict(id='call-1', name=name, args=args), stepIdx=19), session, env)
        self.assertEqual(r['code'], 0, r)
        return r['out']

    def assertSharedDenied(self, out, label):
        decision = json.loads(out)['hookSpecificOutput']
        self.assertEqual((decision['hookEventName'], decision['permissionDecision']), ('PreToolUse', 'deny'), label)
        return decision['permissionDecisionReason']

    def assertAgyDenied(self, out, label):
        data = json.loads(out)
        self.assertEqual(data.get('decision'), 'deny', label)
        self.assertLessEqual(set(data), {'decision', 'reason'}, label)
        return data['reason']

    def test_the_agy_hook_file_has_the_shape_agy_reads(self):
        self.assertEqual(sorted(self.agy), ['PreToolUse', 'SessionStart'])
        (pre,) = self.agy['PreToolUse']
        for name in ('run_command', 'invoke_subagent'):
            self.assertTrue(re.fullmatch(pre['matcher'], name), name)
        for name in ('read_file', 'write_file', 'edit_file', 'search_web'):
            self.assertFalse(re.fullmatch(pre['matcher'], name), name)
        (begin,) = self.agy['SessionStart']
        for entry in (*pre['hooks'], begin):
            self.assertEqual(entry.get('type', 'command'), 'command')
            # agy runs a plugin hook from the plugin folder and older versions set no variable for it.
            self.assertTrue(entry['command'].startswith('./hooks/guard.sh '), entry['command'])
            self.assertNotIn('$', entry['command'])
            self.assertTrue(1 <= entry.get('timeout', 30) <= 30)
        manifest = json.loads((PLUGIN / '.antigravity-plugin/plugin.json').read_text())
        claude = json.loads((PLUGIN / '.claude-plugin/plugin.json').read_text())
        self.assertEqual((manifest['name'], manifest['version']), (claude['name'], claude['version']))
        self.assertLessEqual(set(manifest), {'$schema', 'name', 'displayName', 'description', 'version', 'author', 'homepage', 'repository', 'license', 'keywords'})
        # The file agy reads must not sit where Claude Code and Codex look for theirs.
        self.assertFalse((PLUGIN / 'plugin.json').exists())
        for name in ('status', 'stop'):
            self.assertRegex((PLUGIN / 'skills' / name / 'agents/openai.yaml').read_text(), r'(?m)^policy:\n\s+allow_implicit_invocation: false$')
        self.assertFalse((PLUGIN / 'skills/start/agents/openai.yaml').exists())

    def test_a_pool_belongs_to_the_nearest_session_of_any_client(self):
        for program in CLIENTS:
            session = self.session(program)
            data = self.start(session)
            self.assertEqual(data['main_process'], identity(session.pid), program)
            self.assertEqual(data['kind'], program)
            self.assertFalse(data['reused'])
            again = self.start(session)
            self.assertEqual((again['pool_id'], again['reused']), (data['pool_id'], True), program)
            r = session.run([CHECK, 'status'])
            self.assertEqual(r['code'], 0, r)
            self.assertIn('pool: running ' + data['pool_id'], r['out'], program)
            self.assertNotIn('ERROR', r['out'], program)
            r = session.run([BIN / 'llm-worker', 'pool', 'show'])
            self.assertEqual(json.loads(r['out'])['pool_id'], data['pool_id'], program)
            # Another session of the same client does not see it.
            other = self.session(program, ' other')
            r = other.run([CHECK, 'status'])
            self.assertIn('pool: none', r['out'], program)
            self.assertNotIn('ERROR', r['out'], program)
            r = session.run([BIN / 'llm-worker', 'pool', 'stop'])
            self.assertEqual(json.loads(r['out']), {'stopped': [data['pool_id']]}, program)

    def test_without_a_session_process_the_check_names_the_clients_and_the_ancestors(self):
        for command in ('status', 'stop', 'start'):
            r = self.orphan(CHECK, command)
            self.assertEqual(r['code'], 0, r)
            self.assertNotIn('Traceback', r['out'] + r['err'])
            errors = [line for line in r['out'].splitlines() if line.startswith('ERROR: ')]
            self.assertTrue(errors, r)
            for name in CLIENTS:
                self.assertIn(name, ' '.join(errors), command)
            # The chain this command saw, nearest first, so a report from an unknown client shows what to match.
            (chain,) = [line for line in r['out'].splitlines() if line.startswith('ancestors: ')]
            self.assertRegex(chain, r'^ancestors: \S+\(\d+\)( \S+\(\d+\))*$')
            self.assertNotIn('start command: ', r['out'])
        r = self.orphan(BIN / 'llm-worker', 'pool', 'start', '-C', self.repo, '-w', '1')
        self.assertEqual(r['code'], 2, r)
        self.assertIn('main process not found', r['err'])
        self.assertEqual(list((self.root / 'pools').glob('p-*')), [])

    def test_inside_the_codex_sandbox_nothing_is_guessed(self):
        session = self.session('codex')
        data = self.start(session)
        for command in ('status', 'stop', 'start'):
            r = self.sandboxed(session, [CHECK, command])
            self.assertEqual(r['code'], 0, r)
            errors = [line for line in r['out'].splitlines() if line.startswith('ERROR: ')]
            self.assertTrue(errors, r)
            self.assertIn('sandbox', ' '.join(errors), command)
            self.assertIn('pool: none', r['out'], command)
            for prefix in ('start command: ', 'stop command: ', 'probe command: '):
                self.assertNotIn(prefix, r['out'], command)
        r = self.sandboxed(session, [BIN / 'llm-worker', 'pool', 'start', '-C', self.repo, '-w', '1'])
        self.assertEqual(r['code'], 2, r)
        self.assertIn('sandbox', r['err'])
        self.assertEqual([p.name for p in (self.root / 'pools').glob('p-*')], [data['pool_id']])
        for command in ('show', 'stop'):
            r = self.sandboxed(session, [BIN / 'llm-worker', 'pool', command])
            self.assertEqual(r['code'], 2, r)
            self.assertIn('sandbox', r['err'], command)
        self.assertFalse((Path(data['pool_dir']) / 'STOP').exists())
        # A hook that somehow ran in there has no opinion.
        env = dict(self.env, CLAUDE_PLUGIN_ROOT=str(PLUGIN))
        text = json.dumps(dict(session_id='s', hook_event_name='PreToolUse', tool_name='Bash', tool_input={'command': 'claude -p x'}))
        r = self.sandboxed(session, ['bash', '-c', self.shared['PreToolUse'][0]['hooks'][0]['command']], text, env)
        self.assertEqual((r['code'], r['out']), (0, ''), r)
        # Outside the sandbox the same session still has its pool.
        self.assertIn('pool: running ' + data['pool_id'], session.run([CHECK, 'status'])['out'])

    def test_claude_code_and_codex_block_every_agent_command_through_the_shared_file(self):
        for program in ('claude', 'codex'):
            session = self.session(program)
            self.start(session, '--native-agents', 'off')
            for command in DENIED:
                reason = self.assertSharedDenied(self.shared_tool(session, 'Bash', command=command), program + ': ' + command)
                self.assertTrue(reason.startswith('local-worker: this session is the main of a running worker pool'), reason)
                for name in CLIENTS:
                    self.assertIn(name, reason)
                self.assertNotIn('/local-worker:', reason)
            for command in PASSED:
                self.assertEqual(self.shared_tool(session, 'Bash', command=command), '', program + ': ' + command)
            # Codex reports spawn_agent under the name Agent.
            reason = self.assertSharedDenied(self.shared_tool(session, 'Agent', prompt='x'), program)
            self.assertTrue(reason.startswith('local-worker: native agents are off'), reason)
            self.assertNotIn('/local-worker:', reason)

    def test_codex_session_start_and_end_use_the_shared_file(self):
        session = self.session('codex')
        self.assertEqual(self.shared_hook('SessionStart', dict(session_id='s', source='startup'), session), [])
        (r,) = self.shared_hook('SessionStart', dict(session_id='s', source='clear'), session)
        self.assertEqual((r['code'], r['out']), (0, ''), r)
        data = self.start(session)
        # Codex gives no reason but "other" when a session ends.
        (r,) = self.shared_hook('SessionEnd', dict(session_id='s', reason='other'), session)
        self.assertEqual((r['code'], r['out']), (0, ''), r)
        self.assertTrue((Path(data['pool_dir']) / 'STOP').exists())
        self.wait_for(lambda: not self.live(data['pool_dir']))
        # Clearing a conversation ends the session in Codex, so the pool does not outlive it: no question, one notice.
        data = self.start(session)
        (r,) = self.shared_hook('SessionStart', dict(session_id='s', source='clear'), session)
        self.assertEqual(r['code'], 0, r)
        answer = json.loads(r['out'])
        self.assertEqual(list(answer), ['systemMessage'])
        self.assertIn('local-worker', answer['systemMessage'])
        self.assertIn('stopped', answer['systemMessage'])
        self.assertNotIn('\n', answer['systemMessage'])
        self.assertTrue((Path(data['pool_dir']) / 'STOP').exists())
        self.wait_for(lambda: not self.live(data['pool_dir']))

    def test_codex_sessions_that_share_one_process_are_told_apart_by_project(self):
        # One long-lived codex process runs the commands of every Codex session on the machine.
        daemon = self.session('codex')
        other = self.root / 'other project'
        (other / 'sub').mkdir(parents=True)
        (other / 'file.txt').write_text('x')
        self.call('git', 'init', '-q', cwd=other)
        self.call('git', 'add', 'file.txt', cwd=other)
        self.call('git', '-c', 'user.name=Fixture', '-c', 'user.email=fixture@local', 'commit', '-qm', 'base', cwd=other)
        (self.repo / 'sub').mkdir()
        outside = self.root / 'no project'
        outside.mkdir()
        first = self.start(daemon)
        # A session in another project, or in no project, neither sees the pool nor is held to its rules.
        for folder in (other, other / 'sub', outside):
            r = daemon.run([CHECK, 'status'], cwd=folder)
            self.assertIn('pool: none', r['out'], folder)
            self.assertNotIn('ERROR', r['out'], folder)
            self.assertEqual(self.shared_tool(daemon, 'Bash', cwd=folder, command='claude -p x'), '', folder)
            self.assertEqual(daemon.run([BIN / 'llm-worker', 'pool', 'show'], cwd=folder)['code'], 1, folder)
        # Sessions in the same project, also from a subfolder, share the pool.
        for folder in (self.repo, self.repo / 'sub'):
            self.assertIn('pool: running ' + first['pool_id'], daemon.run([CHECK, 'status'], cwd=folder)['out'], folder)
            self.assertSharedDenied(self.shared_tool(daemon, 'Bash', cwd=folder, command='claude -p x'), folder)
        # The other project gets a pool of its own, and starting again there reuses it from any folder.
        r = daemon.run([BIN / 'llm-worker', 'pool', 'start', '-C', other, '-w', '1'], cwd=other)
        second = json.loads(r['out'])
        self.assertNotEqual(second['pool_id'], first['pool_id'])
        self.assertFalse(second['reused'])
        again = json.loads(daemon.run([BIN / 'llm-worker', 'pool', 'start', '-C', other, '-w', '1'], cwd=outside)['out'])
        self.assertEqual((again['pool_id'], again['reused']), (second['pool_id'], True))
        self.assertIn('pool: running ' + second['pool_id'], daemon.run([CHECK, 'status'], cwd=other / 'sub')['out'])
        # Ending a session in one project leaves the other project's pool alone.
        (r,) = self.shared_hook('SessionEnd', dict(session_id='s', reason='other'), daemon, cwd=other)
        self.assertEqual(r['code'], 0, r)
        self.assertTrue((Path(second['pool_dir']) / 'STOP').exists())
        self.assertFalse((Path(first['pool_dir']) / 'STOP').exists())
        self.assertEqual(json.loads(daemon.run([BIN / 'llm-worker', 'pool', 'stop'], cwd=outside)['out']), {'stopped': []})
        self.assertEqual(json.loads(daemon.run([BIN / 'llm-worker', 'pool', 'stop'], cwd=self.repo / 'sub')['out']), {'stopped': [first['pool_id']]})
        # Claude Code and agy have one process per session, so the folder does not matter there.
        for program in ('claude', 'agy'):
            session = self.session(program)
            data = self.start(session)
            self.assertIn('pool: running ' + data['pool_id'], session.run([CHECK, 'status'], cwd=outside)['out'], program)

    def test_agy_blocks_through_its_own_file_and_answers_in_its_own_format(self):
        session = self.session('agy')
        env = self.no_python()
        # No pool: the hook ends in the shell.
        for name, args in (('run_command', dict(CommandLine='claude -p x', WaitMsBeforeAsync=5000)), ('invoke_subagent', dict(Subagents=[dict(Prompt='x', Role='reviewer')]))):
            self.assertEqual(self.agy_tool(session, name, env, **args), '', name)
        self.assertFalse(self.mark.exists(), 'python3 was started for a session without a live pool')
        data = self.start(session)
        for command in DENIED:
            reason = self.assertAgyDenied(self.agy_tool(session, 'run_command', CommandLine=command, WaitMsBeforeAsync=5000, toolSummary='run'), command)
            self.assertTrue(reason.startswith('local-worker: this session is the main of a running worker pool'), reason)
            self.assertNotIn('/local-worker:', reason)
        for command in PASSED:
            self.assertEqual(self.agy_tool(session, 'run_command', CommandLine=command, WaitMsBeforeAsync=5000), '', command)
        # Selective mode leaves subagents to the guidance.
        self.assertEqual(self.agy_tool(session, 'invoke_subagent', Subagents=[dict(Prompt='x', Role='reviewer')]), '')
        # Anything unexpected lets the call through.
        for raw in ('', 'not json', '[]', '{"hookEventName": "PreToolUse"}', '{"hookEventName": "PreToolUse", "toolCall": {"name": "run_command"}}', '{"hookEventName": "PreToolUse", "toolCall": {"name": "run_command", "args": {"CommandLine": 7}}}'):
            (r,) = self.agy_hook('PreToolUse', dict(toolCall=dict(name='run_command')), session, raw=raw)
            self.assertEqual((r['code'], r['out']), (0, ''), raw)
        # Worker sessions are left alone.
        self.assertEqual(self.agy_tool(session, 'run_command', dict(self.env, LLM_TASK_MANAGED='1'), CommandLine='claude -p x'), '')
        self.assertEqual(session.run([BIN / 'llm-worker', 'pool', 'stop'])['code'], 0)
        self.assertTrue((Path(data['pool_dir']) / 'STOP').exists())
        self.assertEqual(self.agy_tool(session, 'run_command', CommandLine='claude -p x'), '')
        other = self.session('agy', ' off')
        self.start(other, '--native-agents', 'off')
        reason = self.assertAgyDenied(self.agy_tool(other, 'invoke_subagent', Subagents=[dict(Prompt='x', Role='reviewer')]), 'invoke_subagent')
        self.assertTrue(reason.startswith('local-worker: native agents are off'), reason)

    def test_agy_is_told_to_ask_once_when_a_new_conversation_starts_under_a_live_pool(self):
        session = self.session('agy')
        (r,) = self.agy_hook('SessionStart', {}, session)
        self.assertEqual((r['code'], r['out']), (0, ''), r)
        data = self.start(session, '--native-agents', 'off')
        (r,) = self.agy_hook('SessionStart', {}, session)
        self.assertEqual(r['code'], 0, r)
        answer = json.loads(r['out'])
        self.assertEqual(list(answer), ['injectSteps'])
        (step,) = answer['injectSteps']
        self.assertEqual(list(step), ['systemMessage'])
        context = step['systemMessage']['systemMessage']
        for text in (data['pool_id'], data['task_command'], str(PLUGIN / 'prompts/orchestrator.md'), str(PLUGIN / 'bin/llm-worker') + ' pool stop --pool ' + data['pool_id'], 'ask the user once', 'Native delegation mode: off'):
            self.assertIn(text, context)
        self.assertNotIn('/local-worker:', context)
        self.assertNotIn(str(PLUGIN / 'prompts/native-agents.md'), context)
        (r,) = self.agy_hook('SessionStart', {}, session, dict(self.env, LLM_TASK_MANAGED='1'))
        self.assertEqual((r['code'], r['out']), (0, ''), r)
        # A subagent's conversation has another conversation as its root and is not asked.
        (r,) = self.agy_hook('SessionStart', dict(rootConversationId='11111111-0cba-4100-8142-c61503f6c587'), session)
        self.assertEqual((r['code'], r['out']), (0, ''), r)
        (r,) = self.agy_hook('SessionStart', dict(rootConversationId='ec33ebf9-0cba-4100-8142-c61503f6c587'), session)
        self.assertIn('injectSteps', json.loads(r['out']))
        # A Claude Code session keeps its own answer format.
        claude = self.session('claude')
        self.start(claude)
        (r,) = self.shared_hook('SessionStart', dict(session_id='s', source='clear'), claude)
        self.assertEqual(sorted(json.loads(r['out'])), ['hookSpecificOutput', 'systemMessage'])


class ProcessOne(unittest.TestCase):
    """Inside the real Codex sandbox the helper is process 1, and in a container process 1 can be the session."""

    def walk(self, chain):
        """find_main over a made-up chain of (pid, comm, first argument), nearest first, ending at process 1."""
        table = {pid: (comm, chain[i + 1][0] if i + 1 < len(chain) else 0, word) for i, (pid, comm, word) in enumerate(chain)}
        with patch.dict(os.environ, {}, clear=False), \
                patch.object(_worker_pool.os, 'getppid', lambda: chain[0][0]), \
                patch.object(_worker_pool, 'process_info', lambda pid: table[pid][:2] if pid in table else (None, 0)), \
                patch.object(_worker_pool, 'command_name', lambda pid: table[pid][2] if pid in table else ''), \
                patch.object(_worker_pool, 'identity', lambda pid: {'pid': pid, 'start': '1', 'boot': 'b'}):
            os.environ.pop('CLAUDE_PID', None)
            return _worker_pool.find_main()

    def test_process_one_is_part_of_the_walk(self):
        with self.assertRaises(_worker_pool.MainNotFound) as caught:
            self.walk([(2, 'bash', 'bash'), (1, 'codex', 'codex-linux-sandbox')])
        self.assertIn('sandbox', str(caught.exception))
        self.assertEqual(self.walk([(7, 'bash', 'bash'), (1, 'codex', 'codex')])['pid'], 1)
        self.assertEqual(self.walk([(7, 'bash', 'bash'), (1, 'node', 'claude')])['pid'], 1)
        with self.assertRaises(_worker_pool.MainNotFound) as caught:
            self.walk([(7, 'bash', 'bash'), (1, 'systemd', '/sbin/init')])
        self.assertIn('main process not found', str(caught.exception))
        self.assertNotIn('sandbox', str(caught.exception))


class Registration(PoolFixture):
    INSTALLED = False

    def test_the_missing_server_message_gives_the_full_command_path(self):
        session = Session(self, 'codex session', 'codex')
        r = session.run([CHECK, 'start'])
        self.assertEqual(r['code'], 0, r)
        (error,) = [line for line in r['out'].splitlines() if line.startswith('ERROR: ')]
        # Only Claude Code puts the plugin's commands on the shell's PATH.
        self.assertIn(str(BIN / 'llm-backend') + ' add ', error)
