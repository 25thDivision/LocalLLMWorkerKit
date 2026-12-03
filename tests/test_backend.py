"""No network/model needed: configuration, namespaces and reasoning routing."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pool_fixture import BIN, PLUGIN, PoolFixture

DUMP = '''#!/usr/bin/env python3
import json,os,sys
print(json.dumps({'args': sys.argv[1:], 'env': {k:v for k,v in os.environ.items() if k.startswith(('ANTHROPIC_','CLAUDE_CODE_')) or k in ('MAX_THINKING_TOKENS','LLM_EFFORT','LLM_WORKER_EFFORT','LLM_MAIN_MANAGED_DELEGATION','CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS')}}))
'''


class BackendTests(PoolFixture):

    def dump(self):
        """A claude stand-in that prints its argv and the model-related environment."""
        (self.mock / 'claude').write_text(DUMP)

    def started(self, *args, env=None):
        return json.loads(self.call(BIN / 'llm-worker', *args, '-p', 'hi', env=env).stdout)

    def prompt(self, data):
        return data['args'][data['args'].index('--append-system-prompt') + 1]


class NotConfigured(BackendTests):
    INSTALLED = False

    def test_install_only_without_server_and_fail_closed_execution(self):
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        self.assertFalse(conf.exists())
        self.assertTrue((BIN / 'worker-task').is_file())
        r = self.call(BIN / 'llm-worker', '-p', 'hi', code=2)
        self.assertIn('llm-backend add', r.stderr)
        self.assertNotIn('install.sh', r.stderr)
        self.assertNotIn('Traceback', r.stderr)
        self.assertFalse((conf / 'env').exists())


class Registered(BackendTests):
    INSTALLED = False

    def test_configuration_is_private_offline_and_all_tiers_use_exact_alias(self):
        self.dump()
        self.register('lab', 'lab-flash-alias')
        data = self.started()
        self.assertNotIn('--effort', data['args'])
        self.assertNotIn('CLAUDE_CODE_EFFORT_LEVEL', data['env'])
        self.assertEqual(data['env']['ANTHROPIC_BASE_URL'], 'https://lab.invalid')
        for tier in ('OPUS', 'SONNET', 'HAIKU', 'FABLE'):
            self.assertEqual(data['env'][f'ANTHROPIC_DEFAULT_{tier}_MODEL'], 'lab-flash-alias')
        self.assertIn('Implementer discipline', self.prompt(data))
        self.assertEqual(data['env']['CLAUDE_CODE_SUBAGENT_MODEL_FORCE'], '1')
        saved = Path(self.env['LLM_WORKER_CONF_DIR']) / 'backends' / 'lab.json'
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)

    def test_legacy_command_names_share_runtime_and_protect_managed_routing(self):
        self.dump()
        self.register('lab', 'lab-flash-alias')
        env = dict(self.env); env.pop('LLM_WORKER_CONF_DIR', None)
        env['CLAUDE_WORKER_CONF_DIR'] = str(Path(self.env['LLM_WORKER_CONF_DIR']))
        data = self.started(env=env)
        self.assertEqual(data['env']['ANTHROPIC_MODEL'], 'lab-flash-alias')
        self.assertEqual(data['env']['ANTHROPIC_BASE_URL'], 'https://lab.invalid')
        refused = self.call(BIN / 'llm-worker', '--model', 'override', env=dict(env, DEEPSEEK_TASK_MANAGED='1'), code=2)
        self.assertNotIn('Traceback', refused.stderr)


class Installed(BackendTests):

    def test_defaults_file_never_provides_credentials(self):
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        (conf / 'gateway.env').write_text("export LLM_BASE_URL=http://gateway.invalid\nexport LLM_AUTH_MODE=api_key\nexport LLM_API_KEY=''\n")
        r = self.call(BIN / 'llm-worker', '-p', 'hi', code=2)
        self.assertIn('backend configuration invalid', r.stderr)
        self.assertNotIn('Traceback', r.stderr)
        self.assertNotIn('offline', r.stdout + r.stderr)

    def test_role_override_does_not_retain_implementer_instructions(self):
        self.dump()
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        (conf / 'env.impl').write_text((conf / 'env').read_text())
        (conf / 'env.impl').chmod(0o600)
        env = dict(self.env, LLM_WORKER_ROLE='reviewer', LLM_WORKER_EFFORT='high')
        data = self.started('-P', 'impl', env=env)
        prompt = self.prompt(data)
        self.assertIn('Independent reviewer', prompt)
        self.assertNotIn('Implementer discipline', prompt)
        self.assertNotIn('CLAUDE_CODE_EFFORT_LEVEL', data['env'])
        self.assertNotIn('--effort', data['args'])

    def test_all_worker_profiles_use_one_gateway_even_with_stale_profile_urls(self):
        self.dump()
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        profile = conf / 'env.impl'
        profile.write_text((conf / 'env').read_text())
        profile.chmod(0o600)
        with profile.open('a') as out:
            out.write('export LLM_BASE_URL=https://old-profile.invalid\nexport LLM_API_KEY=old-private-profile-key\nexport LLM_AUTH_MODE=api_key\n')
        env = dict(self.env, ANTHROPIC_BASE_URL='https://inherited.invalid', CLAUDE_CODE_DISABLE_EXPLORE_PLAN_AGENTS='1',
                   CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS='1', LLM_MAIN_MANAGED_DELEGATION='1')
        data = self.started('-P', 'impl', env=env)
        self.assertEqual(data['env']['ANTHROPIC_BASE_URL'], 'http://gateway.invalid')
        self.assertEqual(data['env']['ANTHROPIC_AUTH_TOKEN'], 'litellm-no-auth')
        self.assertEqual(data['env']['ANTHROPIC_MODEL'], 'mock-default')
        for k in ('CLAUDE_CODE_DISABLE_EXPLORE_PLAN_AGENTS', 'CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS', 'LLM_MAIN_MANAGED_DELEGATION'):
            self.assertNotIn(k, data['env'])
        self.assertNotIn('old-private-profile-key', json.dumps(data))

    def test_missing_shared_gateway_does_not_fall_back_to_profile_connection(self):
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        (conf / 'gateway.env').unlink()
        # Without the gateway file the settings layout stops being a server, so name it.
        p = self.call(BIN / 'llm-worker', '-B', 'default', '-p', 'do not run', code=2)
        self.assertIn('shared gateway missing', p.stderr)
        self.assertFalse(p.stdout)

    def test_legacy_profiles_and_inherited_effort_do_not_reach_either_model(self):
        self.dump()
        conf = Path(self.env['LLM_WORKER_CONF_DIR'])
        with (conf / 'env').open('a') as f:
            f.write('export LLM_EFFORT=max\n')
        env = dict(self.env, LLM_EFFORT='max', LLM_WORKER_EFFORT='high',
                   CLAUDE_CODE_EFFORT_LEVEL='low', MAX_THINKING_TOKENS='4096')
        data = self.started(env=env)
        self.assertNotIn('--effort', data['args'])
        for key in ('LLM_EFFORT', 'LLM_WORKER_EFFORT', 'CLAUDE_CODE_EFFORT_LEVEL', 'MAX_THINKING_TOKENS'):
            self.assertNotIn(key, data['env'])

    def test_managed_effort_override_and_profile_traversal_refused(self):
        for args in (['-P', '../other'], ['--effort', 'low']):
            result = self.call(BIN / 'llm-worker', *args, env=dict(self.env, LLM_TASK_MANAGED='1'), code=2)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn('Traceback', result.stderr)


class ProbeTests(unittest.TestCase):
    def setUp(self):
        import runpy
        self.probe = runpy.run_path(str(PLUGIN / 'libexec/llm-probe'))

    def execute(self, responses, models=False):
        import io
        from unittest.mock import patch
        self.requests = []
        class Opener:
            def open(inner, request, timeout):
                self.requests.append(request)
                body = responses.pop(0)
                return io.BytesIO(body.encode() if isinstance(body, str) else json.dumps(body).encode())
        from contextlib import redirect_stdout
        settings = dict(LLM_BASE_URL='https://lab.invalid/anthropic', LLM_AUTH_MODE='api_key',
                        LLM_API_KEY='offline-only-key', LLM_MODEL='exact-lab-id')
        with patch.dict(self.probe['main'].__globals__, config=lambda _: settings), \
             patch('urllib.request.build_opener', return_value=Opener()), \
             patch('sys.argv', ['llm-probe'] + (['--models'] if models else [])), redirect_stdout(io.StringIO()):
            return self.probe['main']()

    def test_probe_preserves_thinking_and_tool_content_for_continuation(self):
        content = [{'type': 'thinking', 'thinking': 'fixture thinking', 'signature': 'fixture'},
                   {'type': 'tool_use', 'id': 'call-1', 'name': 'get_time', 'input': {'tz': 'Asia/Seoul'}}]
        result = self.execute([{'type': 'message', 'content': content},
                               {'type': 'message', 'stop_reason': 'end_turn', 'content': [{'type': 'text', 'text': '12:00'}]},
                               'event: message_start\n\nevent: message_stop\n'])
        self.assertEqual(result, 0)
        first, continuation, stream = [json.loads(r.data) for r in self.requests]
        self.assertEqual(first['model'], 'exact-lab-id')
        for body in (first, continuation, stream):
            self.assertNotIn('effort', body.get('output_config', {}))
        self.assertEqual(continuation['messages'][1]['content'], content)
        self.assertTrue(stream['stream'])
        self.assertNotIn('offline-only-key', str(first))

    def test_probe_uses_shared_gateway_not_the_selected_profile_url(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'env.qwen').write_text('export LLM_BASE_URL=https://stale.invalid\nexport LLM_MODEL=qwen-profile-model\nexport LLM_API_KEY=stale-key\n')
            (root/'gateway.env').write_text('export LLM_BASE_URL=http://gateway.invalid\nexport LLM_AUTH_MODE=none\nexport LLM_API_KEY=\n')
            with patch.dict(os.environ,{'LLM_WORKER_CONF_DIR':str(root)}):
                values=self.probe['config']('qwen')
            self.assertEqual(values['LLM_BASE_URL'],'http://gateway.invalid')
            self.assertEqual(values['LLM_MODEL'],'qwen-profile-model')
            self.assertEqual(values['LLM_API_KEY'],'')

    def test_probe_rejects_incomplete_shared_gateway_instead_of_using_profile_keys(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'env').write_text('export LLM_BASE_URL=https://stale.invalid\nexport LLM_MODEL=mock-default\nexport LLM_API_KEY=stale-key\n')
            gateway = root / 'gateway.env'
            for text in ('export LLM_AUTH_MODE=none\n',
                         'export LLM_BASE_URL=https://lab.invalid\nexport LLM_AUTH_MODE=api_key\n'):
                gateway.write_text(text)
                with self.subTest(text=text), patch.dict(os.environ, {'LLM_WORKER_CONF_DIR': str(root)}):
                    with self.assertRaises(ValueError):
                        self.probe['config']('')

    def test_probe_rejects_missing_tool_call(self):
        with self.assertRaisesRegex(ValueError, 'no tool_use'):
            self.execute([{'type': 'message', 'content': [{'type': 'text', 'text': 'done'}]}])

    def test_models_only_never_sends_generation_request(self):
        self.assertEqual(self.execute([{'data': [{'id': 'exact-lab-id'}]}], models=True), 0)
        self.assertEqual(len(self.requests), 1)
        self.assertIsNone(self.requests[0].data)


if __name__ == '__main__':
    unittest.main()
