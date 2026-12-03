"""llm-worker status: live pools, queued and running tasks, and requests waiting on the server."""
import json
import os
import re
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from pool_fixture import BIN, PoolFixture
from _worker_pool import create
from _worker_status import cells, render, target
KIT = Path(__file__).resolve().parents[1]


class Status(PoolFixture):

    def pool(self, count='1', labels=None):
        with patch.dict(os.environ, self.env, clear=True):
            folder, data = create(self.repo, 'claude', count, ['default'], [], [], labels or [], 'status')
        return (folder, data)

    def serve(self, folder, slot):
        return self.process([BIN / 'llm-worker', 'serve', '--pool-dir', str(folder), '--worker-id', slot['worker_id']])

    def submit(self, folder, **extra):
        env = dict(self.env, LLM_POOL_DIR=str(folder), LLM_TASK_HOME=str(folder / 'tasks'))
        spec = dict(purpose='pool fixture', repository=str(self.repo), instructions=json.dumps(extra), role='implementer', allowed_paths=['reports/'], verify=['test -s reports/model.txt'], timeout=8, verify_timeout=2)
        path = self.root / ('spec-' + str(time.monotonic_ns()) + '.json')
        path.write_text(json.dumps(spec))
        task = self.call(BIN / 'worker-task', 'submit', path, env=env).stdout.strip()
        return (task, env)

    def status(self, *args):
        return self.call(BIN / 'llm-worker', 'status', *args).stdout

    def row(self, text, word):
        return next(line for line in text.splitlines() if re.search(r'\b' + word + r'\b', line))

    def test_running_and_queued_tasks_with_the_request_phase_from_the_session_record(self):
        self.assertIn('No live pools', self.status())
        folder, data = self.pool(count='1', labels=['워커 하나'])
        self.serve(folder, data['workers'][0])
        first, _ = self.submit(folder, sleep=6)
        second, _ = self.submit(folder)
        end = time.monotonic() + 5
        while time.monotonic() < end:
            state = json.loads((folder / 'tasks' / first / 'state.json').read_text())
            if state['state'] == 'running' and state.get('child'):
                break
            time.sleep(0.02)
        # Without a session record the phase is not guessed.
        text = self.status()
        self.assertRegex(self.row(text, 'project'), r'claude \(main unknown\) +\d+s +1/1 +1/3 +1 +-$')
        self.assertRegex(self.row(text, 'running'), r'워커 하나 +running +\d+s +\S+:mock-default +implementer +pool fixture')
        self.assertRegex(self.row(text, 'queued'), r'워커 하나 +queued +\d+s +\S+:mock-default +implementer +pool fixture')
        self.assertIn('Requests in flight: 0 (0 waiting, 0 receiving, 1 unknown)', text)
        self.assertNotIn(first, text)
        self.assertNotIn(data['pool_id'], text)
        with_ids = self.status('--ids')
        self.assertIn(first, with_ids)
        self.assertIn(data['pool_id'], with_ids)
        # The worker's own Claude Code record: a request is open until a response block is written.
        record = self.root / 'home/.claude/projects' / re.sub('[^A-Za-z0-9]', '-', state['worktree']) / 'session.jsonl'
        record.parent.mkdir(parents=True)
        sent = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(time.time() - 95))
        dump = lambda entry: json.dumps(entry, separators=(',', ':'))  # the CLI writes compact lines
        lines = [dump({'type': 'api-request-shape', 'shape': {}}), dump({'type': 'api-request', 'id': 'r1', 'timestamp': sent})]
        record.write_text('\n'.join(lines) + '\n')
        text = self.status()
        self.assertRegex(self.row(text, 'server'), r'server +1m3\ds +\d+s +\S+:mock-default +implementer')
        self.assertRegex(text, r'Requests in flight: 1 \(1 waiting, 0 receiving\), longest wait 1m3\ds')
        block = {'type': 'assistant', 'requestRef': 'r1', 'message': {'content': [{'type': 'tool_use', 'id': 'u1'}]}}
        record.write_text(record.read_text() + dump(block) + '\n')
        text = self.status()
        self.assertRegex(self.row(text, 'tool'), r'워커 하나 +tool +\d+s')
        self.assertIn('Requests in flight: 0 (0 waiting, 0 receiving)', text)
        result = {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'u1'}]}}
        record.write_text(record.read_text() + dump(result) + '\n{"type":"assistant","requ')
        self.assertIn('Requests in flight: 1 (0 waiting, 1 receiving)', self.status())
        # An unreadable layout falls back to plain running instead of failing the whole view.
        record.write_text('{"type":"api-request","id":"r2"}\n')
        self.assertIn('1 unknown', self.status())

    def test_stopped_pools_only_with_all(self):
        folder, data = self.pool(count='1')
        self.assertIn('No live pools', self.status())
        text = self.status('--all')
        self.assertRegex(self.row(text, 'project'), r'claude +\d+s +stopped +- +0 +-$')
        self.assertIn('No running or queued tasks.', text)

    def test_layout_marks_a_lost_main_separates_shared_projects_and_fits_the_width(self):
        task = lambda state, wait, purpose: {'id': 't-1', 'worker': 'llm-worker-1', 'state': state, 'wait': wait, 'time': 4000, 'model': '113.161:mock-flash', 'role': 'implementer', 'purpose': purpose}
        pools = [
            {'id': 'p-lost', 'project': '/work/proj', 'kind': 'claude', 'main': 'gone', 'up': 90000, 'workers': 2, 'slots': (1, 2),
             'tasks': [task('server', 700, '한글 설명이 길게 이어지는 태스크 ' * 4)], 'finished': {'succeeded': 7, 'failed': 1}},
            {'id': 'p-live', 'project': '/work/proj', 'kind': 'claude', 'main': 'alive', 'up': 50, 'workers': 8, 'slots': (1, 2),
             'tasks': [task('queued', None, 'short')], 'finished': {}},
        ]
        lines = render(pools)
        self.assertIn('! proj/claude: the main is gone but 2 workers are alive. Stop them: llm-worker stop p-lost', lines)
        self.assertRegex(lines[1], r'^proj +claude \(main gone\) +1d01h +1/2 +1/2 +0 +7 ok, 1 failed$')
        self.assertRegex(lines[2], r'^proj +claude +50s +0/8 +1/2 +1 +-$')
        self.assertTrue(lines[6].startswith('proj/claude  llm-worker-1  server') and lines[7].startswith('proj/claude'), lines)
        self.assertEqual(lines[-1], 'Requests in flight: 1 (1 waiting, 0 receiving), longest wait 11m40s')
        for width in (120, 80, 60):
            narrow = render(pools, width=width)
            self.assertTrue(all(cells(line) <= width for line in narrow if not line.startswith(('!', 'Requests'))), narrow)
            self.assertTrue(any(line.endswith('…') for line in narrow))
        self.assertIn('ROLE', render(pools, width=120)[5])
        self.assertNotIn('ROLE', render(pools, width=60)[5])
        self.assertIn('MODEL', render(pools, width=80)[5])

    def test_model_column_names_the_server_by_its_last_two_octets(self):
        self.assertEqual(target({'backend_url': 'http://203.0.113.161:4000', 'model': 'mock-flash'}), '113.161:mock-flash')
        self.assertEqual(target({'backend_url': 'https://lab.example.org', 'model': 'm'}), 'lab.example.org:m')
        self.assertEqual(target({'model': 'm'}), 'm')
        self.assertEqual(target({'backend': 'missing-server', 'model': 'm'}), 'm')
if __name__ == '__main__':
    unittest.main()
