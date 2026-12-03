"""The three skills and the check command their load-time blocks run."""
import json
from pathlib import Path
import re
import shlex
import subprocess
import unittest
from pool_fixture import BIN, PLUGIN, PoolFixture
import test_hooks

CHECK = PLUGIN / 'libexec/skill-check'
SKILLS = PLUGIN / 'skills'
OFF_TEXT = 'Native subagents and forked skills are disabled for this session. Use registered LLM workers for delegation; do not launch another main from Bash.'
POOL_TEXT = 'The owned pool claims queued tasks; do not call worker-task run. Choose model/worker only when needed; otherwise registered role routing and queue load choose them.'


def skill(name):
    """(frontmatter fields as text, body) of a skill file; the frontmatter must open the file."""
    text = (SKILLS / name / 'SKILL.md').read_text()
    assert text.startswith('---\n'), name
    head, body = text[4:].split('\n---\n', 1)
    return head, body


class SkillFiles(unittest.TestCase):

    def test_only_start_may_be_loaded_by_the_model_and_it_asks_first(self):
        self.assertEqual(sorted(p.name for p in SKILLS.iterdir()), ['start', 'status', 'stop'])
        for name in ('start', 'status', 'stop'):
            head, body = skill(name)
            self.assertRegex(head, r'(?m)^name: ' + name + '$')
            self.assertRegex(head, r'(?m)^description: \S')
            if name == 'start':
                # The model may load start by itself; its listing text and its procedure both say to ask the user first.
                self.assertNotIn('disable-model-invocation', head)
                self.assertRegex(head, r'(?m)^when_to_use: .*ask the user before a pool is started')
                self.assertLess(len(re.search(r'(?m)^description: (.*)$', head).group(1)) + len(re.search(r'(?m)^when_to_use: (.*)$', head).group(1)), 1536)
            else:
                self.assertRegex(head, r'(?m)^disable-model-invocation: true$')
            # Without this grant the load-time block is refused outside auto mode and the skill does not load.
            self.assertIn('Bash("${CLAUDE_PLUGIN_ROOT}/libexec/skill-check" *)', head)
            # The load-time block only inspects; it never starts or stops anything.
            blocks = re.findall(r'(?ms)^```!\n(.*?)^```', body)
            self.assertEqual(len(blocks), 1, name)
            self.assertTrue(blocks[0].strip().startswith('"${CLAUDE_PLUGIN_ROOT}/libexec/skill-check" ' + name), blocks[0])
            self.assertNotIn('\n', blocks[0].strip())
            self.assertNotIn('pool start', blocks[0])
            self.assertNotIn('pool stop', blocks[0])
            self.assertNotIn('!`', body)
        head, body = skill('start')
        block = re.search(r'(?ms)^```!\n(.*?)^```', body).group(1)
        # What the user or the model passes never becomes part of a command line that runs by itself.
        self.assertEqual(block.strip(), '"${CLAUDE_PLUGIN_ROOT}/libexec/skill-check" start --session "${CLAUDE_SESSION_ID}" --project "${CLAUDE_PROJECT_DIR}"')
        for name in ('start', 'status', 'stop'):
            self.assertNotIn('$ARGUMENTS', ''.join(re.findall(r'(?ms)^```!\n(.*?)^```', skill(name)[1])), name)
        self.assertEqual(body.count('$ARGUMENTS'), 1)
        after = body[body.index('$ARGUMENTS'):]
        self.assertIn('`"${CLAUDE_PLUGIN_ROOT}/libexec/skill-check" start --session "${CLAUDE_SESSION_ID}" --project "${CLAUDE_PROJECT_DIR}" --`', after)
        self.assertIn('run nothing with them', after)
        self.assertRegex(head, r'(?m)^argument-hint: ')
        for name in ('start', 'stop'):
            self.assertIn('Bash("${CLAUDE_PLUGIN_ROOT}/bin/llm-worker" pool *)', skill(name)[0], name)
        self.assertIn('Bash("${CLAUDE_PLUGIN_ROOT}/bin/llm-probe" *)', head)
        self.assertNotIn('llm-probe', skill('status')[0] + skill('stop')[0])

    def test_start_carries_the_guidance_word_for_word_near_its_top(self):
        head, body = skill('start')
        guidance = (PLUGIN / 'prompts/orchestrator.md').read_text().strip()
        native = (PLUGIN / 'prompts/native-agents.md').read_text().strip()
        for text in (guidance, native, OFF_TEXT, POOL_TEXT):
            self.assertIn(text, body)
        # Compaction keeps only the start of a skill, so the guidance comes before the procedure.
        end = max(body.index(text) + len(text) for text in (guidance, native, OFF_TEXT, POOL_TEXT))
        self.assertLess(end, body.index('```!'))
        self.assertLess(len(head) + end, 12000)
        for text in ('task_command', 'yes or no', 'start command', 'WARNING:', 'ERROR:', 'If you loaded this skill yourself, ask the user once', 'probe command', 'start the pool anyway', 'unused servers:'):
            self.assertIn(text, body[end:], text)
        # Asking comes before any request is sent to a server, and the servers are checked before the pool starts.
        order = [body.index(text, end) for text in ('If you loaded this skill yourself', 'Run each `probe command` line', 'Run the `start command` line')]
        self.assertEqual(order, sorted(order))

    def test_status_and_stop_point_at_the_check_output(self):
        _, body = skill('status')
        self.assertIn('${CLAUDE_PLUGIN_ROOT}/prompts/orchestrator.md', body)
        _, body = skill('stop')
        for text in ('stop command', 'active tasks', 'yes or no'):
            self.assertIn(text, body, text)


class Check(PoolFixture):
    INSTALLED = False

    def setUp(self):
        super().setUp()
        self.main = test_hooks.Session(self, 'main session')

    def check(self, *args, session='main', env=None, cwd=None):
        argv = [CHECK, *args]
        if session == 'main':
            r = self.main.run(argv, '', env, cwd)
        elif session is None:
            p = subprocess.run(list(map(str, argv)), capture_output=True, text=True, env=env or self.env, cwd=cwd or self.repo, timeout=30)
            r = {'code': p.returncode, 'out': p.stdout, 'err': p.stderr}
        else:
            r = session.run(argv, '', env, cwd)
        self.assertEqual(r['code'], 0, r)
        self.assertNotIn('Traceback', r['out'] + r['err'])
        return r['out']

    def start_check(self, *arguments, **options):
        return self.check('start', '--session', 'sess-1', '--project', options.pop('project', self.repo), '--', *arguments, **options)

    def lines(self, out, prefix):
        return [line[len(prefix):] for line in out.splitlines() if line.startswith(prefix)]

    def run_line(self, out, prefix):
        (command,) = self.lines(out, prefix)
        r = self.main.run(shlex.split(command))
        self.assertEqual(r['code'], 0, r)
        return json.loads(r['out'])

    def test_start_check_without_arguments_is_the_check_with_none(self):
        self.register('solo', 'mock-solo')
        bare = self.check('start', '--session', 'sess-1', '--project', self.repo)
        self.assertEqual(bare, self.start_check())
        self.assertEqual(len(self.lines(bare, 'start command: ')), 1)
        self.assertEqual(self.lines(bare, 'ERROR: '), [])

    def test_start_check_reports_what_is_missing_and_never_fails(self):
        out = self.start_check()
        self.assertEqual(out.splitlines()[0], 'LOCAL-WORKER START CHECK')
        (error,) = self.lines(out, 'ERROR: ')
        self.assertIn('llm-backend add', error)
        self.assertEqual(self.lines(out, 'start command: '), [])
        self.register('solo', 'mock-solo')
        plain = self.root / 'plain folder'
        plain.mkdir()
        self.assertIn('Git', ' '.join(self.lines(self.start_check(project=plain), 'ERROR: ')))
        for arguments in (['--bogus'], ['-w', 'zero'], ['-w', '99'], ['--native-agents', 'maybe'], ['-B', 'missing'], ['stray']):
            out = self.start_check(*arguments)
            self.assertEqual(len(self.lines(out, 'ERROR: ')), 1, arguments)
            self.assertEqual(self.lines(out, 'start command: '), [], arguments)
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        (conf / 'backends/broken.json').write_text('{broken')
        out = self.start_check()
        self.assertTrue(self.lines(out, 'ERROR: '))
        self.assertEqual(self.lines(out, 'start command: '), [])
        self.assertEqual(list((self.root / 'pools').glob('p-*')), [], 'the check must not start a pool')

    def test_start_check_prints_the_command_that_starts_the_pool(self):
        self.register('solo', 'mock-solo')
        self.register('duo', 'mock-a', '--model', 'mock-b')
        out = self.start_check()
        self.assertEqual(self.lines(out, 'ERROR: '), [])
        self.assertEqual(self.lines(out, 'WARNING: '), [])
        self.assertEqual(self.lines(out, 'project: '), [str(self.repo)])
        self.assertEqual(self.lines(out, 'servers: '), ['duo (mock-a, mock-b); solo (mock-solo)'])
        self.assertEqual(self.lines(out, 'pool: '), ['none'])
        (command,) = self.lines(out, 'start command: ')
        self.assertEqual(shlex.split(command)[:5], [str(PLUGIN / 'bin/llm-worker'), 'pool', 'start', '-C', str(self.repo)])
        self.assertEqual(list((self.root / 'pools').glob('p-*')), [])
        data = self.run_line(self.start_check('-w', '2', '-B', 'solo', '--native-agents', 'off'), 'start command: ')
        self.assertEqual(([w['backend'] for w in data['workers']], data['native_agents'], data['session_id']), (['solo', 'solo'], 'off', 'sess-1'))
        # With the pool running the check shows it and offers nothing to start.
        out = self.start_check()
        self.assertEqual(self.lines(out, 'pool: '), ['running ' + data['pool_id'] + ' (2 workers, native agents off)'])
        self.assertEqual(self.lines(out, 'task command: '), [data['task_command']])
        self.assertEqual(self.lines(out, 'start command: '), [])
        self.assertEqual(self.lines(out, 'ERROR: '), [])

    def probes(self, out):
        """Probe lines as argument lists; all of them come before the start command."""
        lines = out.splitlines()
        rows = [i for i, line in enumerate(lines) if line.startswith('probe command: ')]
        if rows:
            self.assertLess(rows[-1], next(i for i, line in enumerate(lines) if line.startswith('start command: ')))
        return [shlex.split(lines[i][len('probe command: '):]) for i in rows]

    def test_start_check_prints_one_probe_per_server_and_model_the_pool_would_use(self):
        probe = str(PLUGIN / 'bin/llm-probe')
        row = lambda server, model: [probe, '--backend', server, '--model', model]
        self.register('solo', 'mock-solo')
        self.register('duo', 'mock-a', '--model', 'mock-b')
        # No server named: the pool uses every registered server, and any of a server's models may be chosen by role.
        self.assertEqual(self.probes(self.start_check()), [row('duo', 'mock-a'), row('duo', 'mock-b'), row('solo', 'mock-solo')])
        self.assertEqual(self.probes(self.start_check('-B', 'solo')), [row('solo', 'mock-solo')])
        self.assertEqual(self.probes(self.start_check('-B', 'solo,duo')), [row('solo', 'mock-solo'), row('duo', 'mock-a'), row('duo', 'mock-b')])
        # The servers listed for pools in the settings folder are the ones a pool without -B uses.
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        (conf / 'pool-backends').write_text('duo:3\n')
        self.assertEqual(self.probes(self.start_check()), [row('duo', 'mock-a'), row('duo', 'mock-b')])
        self.assertEqual(self.probes(self.start_check('-B', 'solo')), [row('solo', 'mock-solo')])
        (conf / 'pool-backends').unlink()
        # --no-probe drops the lines and is not passed on to the command that starts the pool.
        out = self.start_check('--no-probe', '-w', '1')
        self.assertEqual(self.probes(out), [])
        (command,) = self.lines(out, 'start command: ')
        self.assertNotIn('probe', command)
        self.assertEqual(self.lines(out, 'ERROR: '), [])
        # Nothing to probe when nothing will be started.
        self.assertEqual(self.probes(self.start_check('--bogus')), [])
        # A printed line runs as it is; these servers do not exist, so the probe reports a failure and no more.
        line = self.probes(self.start_check('-B', 'solo'))[0]
        r = subprocess.run(line, capture_output=True, text=True, env=self.env, cwd=self.repo, timeout=90)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn('llm-probe: compatibility check failed', r.stderr)
        self.assertNotIn('Traceback', r.stderr)
        self.assertEqual(list((self.root / 'pools').glob('p-*')), [], 'neither the check nor the probe starts a pool')
        data = self.run_line(self.start_check('--no-probe', '-w', '1', '-B', 'solo'), 'start command: ')
        self.assertEqual(self.probes(self.start_check()), [], 'a running pool needs no probe')
        self.assertEqual(len(data['workers']), 1)

    def test_start_check_names_the_servers_a_small_pool_leaves_out(self):
        for name, weight in (('four', 3), ('one', 1), ('three', 2), ('two', 4)):
            self.register(name, 'mock-' + name, '--max-parallel', str(weight))
        probed = lambda out: [row[row.index('--backend') + 1] for row in self.probes(out)]
        # Three workers by default and four servers: the lightest one is left out and is not probed.
        out = self.start_check()
        self.assertEqual(self.lines(out, 'ERROR: '), [])
        self.assertEqual(self.lines(out, 'unused servers: '), ['one'])
        self.assertEqual(probed(out), ['four', 'three', 'two'])
        lines = out.splitlines()
        self.assertLess(lines.index('unused servers: one'), min(i for i, line in enumerate(lines) if line.startswith(('probe command: ', 'start command: '))))
        out = self.start_check('-w', '2')
        self.assertEqual(self.lines(out, 'unused servers: '), ['one, three'])
        self.assertEqual(probed(out), ['four', 'two'])
        out = self.start_check('--max-workers', '1')
        self.assertEqual(self.lines(out, 'unused servers: '), ['four, one, three'])
        self.assertEqual(probed(out), ['two'])
        out = self.start_check('--no-probe')
        self.assertEqual(self.lines(out, 'unused servers: '), ['one'])
        self.assertEqual(len(self.lines(out, 'start command: ')), 1)
        # No line when every server gets a worker or the servers were named for this pool.
        for arguments in (['-w', '4'], ['-w', '8'], ['-B', 'one,two']):
            self.assertEqual(self.lines(self.start_check(*arguments), 'unused servers: '), [], arguments)
        self.assertEqual(sorted(probed(self.start_check('-w', '4'))), ['four', 'one', 'three', 'two'])
        # More named servers than workers is reported here, before anything is probed or started.
        for arguments in (['-w', '3', '-B', 'one,two,three,four'], ['-B', 'one,two,three,four']):
            out = self.start_check(*arguments)
            self.assertEqual(len(self.lines(out, 'ERROR: ')), 1, arguments)
            self.assertEqual(self.lines(out, 'start command: '), [], arguments)
            self.assertEqual(self.probes(out), [], arguments)
        # What the check announces is what the pool does.
        data = self.run_line(self.start_check('--no-probe'), 'start command: ')
        self.assertEqual([w['backend'] for w in data['workers']], ['four', 'three', 'two'])

    def test_start_check_names_redirecting_variables_without_their_values(self):
        self.register('solo', 'mock-solo')
        names = ['ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'ANTHROPIC_BASE_URL', 'ANTHROPIC_DEFAULT_OPUS_MODEL', 'ANTHROPIC_MODEL', 'CLAUDE_CODE_USE_BEDROCK']
        env = dict(self.env, **{name: 'hidden-value-' + str(i) for i, name in enumerate(names)}, ANTHROPIC_SMALL_FAST_MODEL='')
        out = self.start_check(env=env)
        self.assertEqual(self.lines(out, 'WARNING: '), ['environment variable set: ' + name for name in names])
        self.assertNotIn('hidden-value', out)
        self.assertEqual(len(self.lines(out, 'start command: ')), 1)

    def test_status_and_stop_checks_follow_the_sessions_pool(self):
        for command, title in (('status', 'LOCAL-WORKER STATUS'), ('stop', 'LOCAL-WORKER STOP CHECK')):
            out = self.check(command)
            self.assertEqual(out.splitlines()[0], title)
            self.assertEqual(self.lines(out, 'pool: '), ['none'])
            self.assertEqual(self.lines(out, 'stop command: '), [])
        self.register('solo', 'mock-solo')
        data = self.run_line(self.start_check('-w', '1'), 'start command: ')
        done = self.call(data['task_command'], 'submit', self.spec()).stdout.strip()
        self.call(data['task_command'], 'wait', done, '--timeout', '10')
        slow = self.call(data['task_command'], 'submit', self.spec(sleep=6)).stdout.strip()
        self.wait_for(lambda: json.loads(self.call(data['task_command'], 'status', slow).stdout)['state'] == 'running')
        out = self.check('status')
        self.assertEqual(self.lines(out, 'pool: '), ['running ' + data['pool_id'] + ' (1 workers, native agents selective)'])
        self.assertEqual(self.lines(out, 'task command: '), [data['task_command']])
        tasks = self.lines(out, 'task: ')
        self.assertEqual([line.split()[:2] for line in tasks], [[done, 'succeeded'], [slow, 'running']])
        self.assertIn('pool fixture', tasks[0])
        # Another session sees neither the pool nor its tasks.
        other = test_hooks.Session(self, 'other session')
        self.assertEqual(self.lines(self.check('status', session=other), 'pool: '), ['none'])
        out = self.check('stop')
        self.assertEqual(self.lines(out, 'active tasks: '), ['1'])
        self.assertFalse((Path(data['pool_dir']) / 'STOP').exists(), 'the check must not stop the pool')
        self.assertEqual(self.run_line(out, 'stop command: '), {'stopped': [data['pool_id']]})
        self.wait_for(lambda: not self.live(data['pool_dir']))
        self.assertEqual(self.lines(self.check('status'), 'pool: '), ['none'])
