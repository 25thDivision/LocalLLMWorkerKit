"""The start check compares the installed version with the published one: a notice for a newer version, a stop below the minimum."""
import json
from pathlib import Path
from pool_fixture import PLUGIN, PoolFixture
from test_hooks import Session

CHECK = PLUGIN / 'libexec/skill-check'
RELEASE = json.loads((PLUGIN / 'release.json').read_text())
INSTALLED = RELEASE['version']


def later(version, by=1):
    parts = [int(part) for part in version.split('.')]
    parts[-1] += by
    return '.'.join(map(str, parts))


class ReleaseFile(PoolFixture):

    def test_the_release_file_agrees_with_the_manifests(self):
        for manifest in ('.claude-plugin/plugin.json', '.antigravity-plugin/plugin.json'):
            self.assertEqual(json.loads((PLUGIN / manifest).read_text())['version'], INSTALLED, manifest)
        number = lambda version: tuple(int(part) for part in version.split('.'))
        self.assertLessEqual(number(RELEASE['minimum']), number(INSTALLED))
        self.assertTrue(RELEASE['source'].startswith('https://raw.githubusercontent.com/'))
        self.assertTrue(RELEASE['source'].endswith('/plugins/local-worker/release.json'))
        self.assertEqual(sorted(RELEASE['update']), ['agy', 'claude', 'codex'])
        for client, command in RELEASE['update'].items():
            self.assertIn(client, command)
            self.assertNotIn('\n', command)
            self.assertLess(len(command), 300)


class Update(PoolFixture):
    INSTALLED = False

    def setUp(self):
        super().setUp()
        self.register('solo', 'mock-solo')
        self.sessions = {}

    def session(self, program):
        if program not in self.sessions:
            self.sessions[program] = Session(self, program + ' session', program)
        return self.sessions[program]

    def published(self, text):
        """Address of a published release file with this text; None is an address nothing answers at."""
        path = self.root / 'published.json'
        if text is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(text if isinstance(text, str) else json.dumps(text))
        return path.as_uri()

    def check(self, text, command='start', program='claude', address=None):
        env = dict(self.env, LLM_WORKER_RELEASE_URL=self.published(text) if address is None else address)
        r = self.session(program).run([CHECK, command], '', env)
        self.assertEqual(r['code'], 0, r)
        self.assertNotIn('Traceback', r['out'] + r['err'])
        return r['out']

    def lines(self, out, prefix):
        return [line[len(prefix):] for line in out.splitlines() if line.startswith(prefix)]

    def assertQuiet(self, out, label=''):
        self.assertEqual(self.lines(out, 'UPDATE: '), [], label)
        self.assertEqual(self.lines(out, 'ERROR: '), [], label)
        self.assertEqual(len(self.lines(out, 'start command: ')), 1, label)

    def test_nothing_is_said_when_the_installed_version_is_current(self):
        self.assertQuiet(self.check(dict(version=INSTALLED, minimum=INSTALLED)))
        self.assertQuiet(self.check(dict(version='0.0.1', minimum='0.0.1')), 'published version is older')
        self.assertQuiet(self.check(dict(version=INSTALLED)), 'no minimum published')

    def test_a_newer_version_is_announced_with_the_command_of_this_client(self):
        newer = later(INSTALLED)
        for program in ('claude', 'codex', 'agy'):
            out = self.check(dict(version=newer, minimum=INSTALLED), program=program)
            notice = self.lines(out, 'UPDATE: ')
            self.assertEqual(len(notice), 2, out)
            self.assertIn(newer, notice[0])
            self.assertIn(INSTALLED, notice[0])
            # Without published commands, the commands that came with the installed copy are shown.
            self.assertTrue(notice[1].endswith(RELEASE['update'][program]), notice[1])
            # A notice does not keep the pool from starting.
            self.assertEqual(self.lines(out, 'ERROR: '), [])
            self.assertEqual(len(self.lines(out, 'start command: ')), 1)

    def test_published_commands_replace_the_installed_ones_when_they_are_plain_single_lines(self):
        newer = later(INSTALLED)
        out = self.check(dict(version=newer, update=dict(codex='codex plugin corrected-command')), program='codex')
        self.assertTrue(self.lines(out, 'UPDATE: ')[1].endswith('codex plugin corrected-command'))
        # A client the published file does not mention keeps the installed command.
        out = self.check(dict(version=newer, update=dict(codex='codex plugin corrected-command')), program='agy')
        self.assertTrue(self.lines(out, 'UPDATE: ')[1].endswith(RELEASE['update']['agy']))
        for bad in ('two\nlines', 'tab\there', 'x' * 301, '', 7, ['list'], 'bell\x07'):
            out = self.check(dict(version=newer, update=dict(claude=bad)))
            notice = self.lines(out, 'UPDATE: ')
            self.assertEqual(len(notice), 2, repr(bad))
            self.assertTrue(notice[1].endswith(RELEASE['update']['claude']), repr(bad))
        out = self.check(dict(version=newer, update='not a table'))
        self.assertTrue(self.lines(out, 'UPDATE: ')[1].endswith(RELEASE['update']['claude']))

    def test_below_the_published_minimum_no_pool_is_started(self):
        newer = later(INSTALLED, 2)
        for program in ('claude', 'codex', 'agy'):
            out = self.check(dict(version=newer, minimum=later(INSTALLED)), program=program)
            (error,) = self.lines(out, 'ERROR: ')
            self.assertIn('minimum', error)
            self.assertIn(INSTALLED, error)
            self.assertIn(later(INSTALLED), error)
            self.assertEqual(self.lines(out, 'start command: '), [])
            self.assertEqual(self.lines(out, 'probe command: '), [])
            notice = self.lines(out, 'UPDATE: ')
            self.assertEqual(len(notice), 2, out)
            self.assertTrue(notice[1].endswith(RELEASE['update'][program]))
        # A minimum at or below the installed version does not stop anything.
        out = self.check(dict(version=newer, minimum=INSTALLED))
        self.assertEqual(self.lines(out, 'ERROR: '), [])

    def test_an_unreachable_or_broken_release_file_changes_nothing(self):
        for label, text in (('missing', None), ('not json', 'oops'), ('a list', '[]'), ('empty', ''), ('no version', dict(minimum='x')),
                            ('odd version', dict(version='next', minimum='soon')), ('numbers', dict(version=2, minimum=3)),
                            ('huge', json.dumps(dict(version=later(INSTALLED), pad='x' * 200000)))):
            self.assertQuiet(self.check(text), label)
        # A minimum that cannot be read is ignored; the newer version is still announced.
        out = self.check(dict(version=later(INSTALLED), minimum='soon'))
        self.assertEqual(len(self.lines(out, 'UPDATE: ')), 2)
        self.assertEqual(self.lines(out, 'ERROR: '), [])
        for address in ('http://127.0.0.1:9/release.json', 'ftp://example.invalid/release.json', 'not an address'):
            self.assertQuiet(self.check('unused', address=address), address)

    def test_an_empty_address_turns_the_check_off(self):
        self.published(dict(version=later(INSTALLED, 5), minimum=later(INSTALLED, 5)))
        self.assertQuiet(self.check('unused', address=''))

    def test_only_starting_a_pool_looks_at_the_published_version(self):
        blocked = dict(version=later(INSTALLED, 2), minimum=later(INSTALLED))
        for command in ('status', 'stop'):
            out = self.check(blocked, command)
            self.assertEqual(self.lines(out, 'UPDATE: '), [], command)
            self.assertEqual(self.lines(out, 'ERROR: '), [], command)
        # A pool that is already running is left alone.
        session = self.session('claude')
        r = session.run([PLUGIN / 'bin/llm-worker', 'pool', 'start', '-C', self.repo, '-w', '1'])
        self.assertEqual(r['code'], 0, r)
        out = self.check(blocked)
        self.assertIn('pool: running', out)
        self.assertEqual(self.lines(out, 'UPDATE: '), [])
        self.assertEqual(self.lines(out, 'ERROR: '), [])
