---
name: stop
description: Stop this session's local worker pool.
disable-model-invocation: true
allowed-tools:
  - 'Bash("${CLAUDE_PLUGIN_ROOT}/libexec/skill-check" *)'
  - 'Bash("${CLAUDE_PLUGIN_ROOT}/bin/llm-worker" pool *)'
---
```!
"${CLAUDE_PLUGIN_ROOT}/libexec/skill-check" stop
```

If the block above is still a command line and not a report that starts with `LOCAL-WORKER STOP CHECK`, your client (Codex, agy or another client that reads this file as plain text) did not run it. The plugin folder is the parent of the `skills` folder this file is under (this file is `<plugin folder>/skills/stop/SKILL.md`). Run `<plugin folder>/libexec/skill-check stop` with your shell tool and use its output. "The Bash tool" below means your shell tool. In Codex, run this command and the `stop command` outside the sandbox, with escalated permissions.

1. Show the output.
2. With `pool: none` say there is nothing to stop, and stop here.
3. If `active tasks` is not 0, tell the user those tasks will be cancelled and ask whether to stop anyway, yes or no (accept y, n, 예, 아니오). On no, leave the pool running and stop here.
4. Otherwise, or on yes, run the `stop command` line with the Bash tool exactly as printed and report what it printed.
5. After the stop command succeeds the delegation guidance no longer applies and the session continues as an ordinary one.
