---
name: status
description: Show this session's local worker pool and its tasks.
disable-model-invocation: true
allowed-tools:
  - 'Bash("${CLAUDE_PLUGIN_ROOT}/libexec/skill-check" *)'
---
```!
"${CLAUDE_PLUGIN_ROOT}/libexec/skill-check" status
```

Show the output to the user as it is. If a pool is running, this session is its main; if the delegation guidance is no longer in context, read `${CLAUDE_PLUGIN_ROOT}/prompts/orchestrator.md` (and, for native agents `selective`, `${CLAUDE_PLUGIN_ROOT}/prompts/native-agents.md`) and follow it, using the printed `task command` for every worker-task call.
