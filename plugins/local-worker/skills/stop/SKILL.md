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

1. Show the output.
2. With `pool: none` say there is nothing to stop.
3. If `active tasks` is not 0, tell the user those tasks will be cancelled and ask whether to stop anyway, yes or no (accept y, n, 예, 아니오).
4. Otherwise, or on yes, run the `stop command` line with the Bash tool exactly as printed and report what it printed.
5. After the pool is stopped the delegation guidance no longer applies and the session continues as an ordinary one.
