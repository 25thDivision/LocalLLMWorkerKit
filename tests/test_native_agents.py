"""Selective defaults and explicit native opt-out; no model or account calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from pool_fixture import BIN, PoolFixture

KIT = Path(__file__).resolve().parents[1]
MOCK = '''#!/usr/bin/env python3
import json, os, sys
keys = ('LLM_MAIN_NATIVE_AGENTS', 'LLM_MAIN_MANAGED_DELEGATION',
        'CLAUDE_CODE_DISABLE_EXPLORE_PLAN_AGENTS', 'CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS',
        'ANTHROPIC_BASE_URL', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_SUBAGENT_MODEL_FORCE')
print(json.dumps(dict(args=sys.argv[1:], env={k: os.environ[k] for k in keys if k in os.environ})))
'''


class NativeAgents(PoolFixture):

    def test_worker_does_not_inherit_main_native_mode(self):
        (self.mock / 'claude').write_text(MOCK)
        result = subprocess.run([str(BIN / 'llm-worker'), '-p', 'fixture'],
                                env=dict(self.env, LLM_MAIN_NATIVE_AGENTS='selective', LLM_MAIN_MANAGED_DELEGATION='1'),
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        env = json.loads(result.stdout)['env']
        self.assertNotIn('LLM_MAIN_NATIVE_AGENTS', env)
        self.assertNotIn('LLM_MAIN_MANAGED_DELEGATION', env)
if __name__ == '__main__':
    unittest.main()
