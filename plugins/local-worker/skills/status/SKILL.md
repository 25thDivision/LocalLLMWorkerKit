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

If the block above is still a command line and not a report that starts with `LOCAL-WORKER STATUS`, your client (Codex, agy or another client that reads this file as plain text) did not run it. The plugin folder is the parent of the `skills` folder this file is under (this file is `<plugin folder>/skills/status/SKILL.md`). Run `<plugin folder>/libexec/skill-check status` with your shell tool and use its output. The same folder stands for the dollar-brace name CLAUDE_PLUGIN_ROOT in the paths below. In Codex, run this command and every worker-task call outside the sandbox, with escalated permissions.

Show the output to the user as it is. If a pool is running, this session is its main; if the delegation guidance is no longer in context, read `${CLAUDE_PLUGIN_ROOT}/prompts/orchestrator.md` (and, for native agents `selective`, `${CLAUDE_PLUGIN_ROOT}/prompts/native-agents.md`) and follow it, using the printed `task command` for every worker-task call; for native agents `off`, do not use native subagents.
