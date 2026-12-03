"""Compatibility across kits: an old task spec runs as-is and admission survives a crashed worker."""
import json
import os
from pathlib import Path
import runpy
import signal
import sys
import time
import unittest
from unittest.mock import patch
from pool_fixture import BIN, PLUGIN, PoolFixture


class Migration(PoolFixture):

    def pool(self, main):
        return json.loads(self.call(BIN / 'llm-worker', 'pool', 'start', '-C', self.repo,
                                    '--main-pid', main.pid, '-w', '1').stdout)

    def test_original_task_without_new_fields_can_run_without_rewriting_its_spec(self):
        spec = self.root / 'legacy-task.json'
        spec.write_text(json.dumps(dict(purpose='legacy', repository=str(self.repo), instructions='{}', allowed_paths=['reports/'], verify=['test -s reports/model.txt'])))
        tid = self.call(BIN / 'worker-task', 'submit', spec).stdout.strip()
        folder = self.legacy / tid
        data = json.loads((folder / 'spec.json').read_text())
        for key in ('role', 'worker_permissions', 'backend', 'model', 'worker_id', 'max_turns', 'inputs', 'effort'):
            data.pop(key, None)
        (folder / 'spec.json').write_text(json.dumps(data))
        with patch.dict(os.environ, self.env, clear=True):
            digest = runpy.run_path(str(PLUGIN / 'libexec/worker-task'))['digest']
        state = json.loads((folder / 'state.json').read_text())
        state['spec_digest'] = digest(data)
        (folder / 'state.json').write_text(json.dumps(state))
        before = (folder / 'spec.json').read_bytes()
        record = json.loads(self.call(BIN / 'worker-task', 'run', tid).stdout)
        self.assertEqual(record['state'], 'succeeded')
        self.assertEqual((folder / 'spec.json').read_bytes(), before)

    def test_project_admission_survives_pool_worker_crash(self):
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        with (conf / 'env').open('a') as out:
            out.write('export LLM_PROJECT_PARALLEL=1\n')
        first = self.sleeper()
        one = self.pool(first)
        a = self.call(one['task_command'], 'submit', self.spec(sleep=1)).stdout.strip()
        end = time.monotonic() + 8
        while time.monotonic() < end:
            state = json.loads((Path(one['state_dir']) / a / 'state.json').read_text())
            if state.get('worktree') and (Path(state['worktree']) / 'reports/model.txt').is_file():
                break
            time.sleep(0.02)
        else:
            self.fail('task ' + a + ' never reached the model')
        for pid in self.live(one['pool_dir']):
            os.kill(pid, signal.SIGKILL)
        second = self.sleeper()
        two = self.pool(second)
        b = self.call(two['task_command'], 'submit', self.spec()).stdout.strip()
        time.sleep(0.15)
        self.assertEqual(json.loads((Path(two['state_dir']) / b / 'state.json').read_text())['state'], 'queued')
        self.assertEqual(json.loads(self.call(one['task_command'], 'wait', a, '--timeout', '20').stdout)['state'], 'succeeded')
        self.assertEqual(json.loads(self.call(two['task_command'], 'wait', b, '--timeout', '20').stdout)['state'], 'succeeded')


if __name__ == '__main__':
    unittest.main()
