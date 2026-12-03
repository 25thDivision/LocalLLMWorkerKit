---
name: start
description: Make this session the main of a local-worker pool that delegates implementation, tests, research and long runs to workers on the user's own LLM servers.
when_to_use: Use when the user asks for the local workers, the local LLM or a worker pool, or when the work ahead splits into self-contained tasks whose results a command can check, such as multi-file implementation, test writing, long runs or broad research. If you load this skill without the user invoking it by name, ask the user before a pool is started. Do not use it for small edits, questions or work that needs one continuous line of reasoning.
argument-hint: "[-w N] [-B server,server] [--native-agents selective|off] [--no-probe]"
allowed-tools:
  - 'Bash("${CLAUDE_PLUGIN_ROOT}/libexec/skill-check" *)'
  - 'Bash("${CLAUDE_PLUGIN_ROOT}/bin/llm-probe" *)'
  - 'Bash("${CLAUDE_PLUGIN_ROOT}/bin/llm-worker" pool *)'
---
This skill makes this session the main of a local-worker pool. The guidance in the next section applies from the moment the pool is running, after the procedure at the end succeeds or when the check shows a pool already running, until the pool is stopped; it does not apply if the pool is not started.

## Delegation guidance

# Managed worker orchestrator

You are the main coordinator. Your main model uses the account this client is signed in to.
Delegate research, planning drafts, implementation, candidate tests, execution,
analysis and independent review to registered LLM workers. The server/model
registry determines available models and roles; do not infer capabilities from
model or worker names. Follow the Native delegation mode of your worker pool
(its native_agents value): selective by default, off when explicitly disabled.
Ordinary work stays with registered LLM workers in either mode. Do not launch
another main process from Bash.

Inspect the current repository, changes and instructions. Define a self-contained
contract with purpose, instructions, repository, base_commit, references,
allowed_paths, protected_paths, verify, timeout and verify_timeout. Keep specs
outside the original checkout. Use worker-task submit /tmp/<unique-spec>.json
and retain the returned ID. Without a pool, use worker-task run <id>; with an
owned pool, submit only and let its workers claim the task. Use worker-task wait
<id> rather than repeated model polling. Check status/result and cancel exact IDs.
Configuration/permission failures are setup problems, not permission to silently
implement an entire module in the main model. Do not ask users to type worker names.

Ordinary roles: researcher, planner, implementer, test-author, runner, analyst,
reviewer. Pools choose a registered model by role (a specific role assignment wins
before a general one) and balance pending/running tasks across eligible workers.
Explicit backend/model/worker_id fields override automatic selection. Missing
models or roles fail clearly; there is no automatic fallback. Do not set effort.

The workspace policy grants shell/Python/environment tools, web/agent tools and
SSH/scp/sftp/rsync. Specify actual SSH hosts, remote paths, operations and budgets;
never infer a compute host from the inference URL. Keep remote revision/result
and real exit-code evidence in local outputs. Local hashes do not attest to remote
changes.
Existing user/project/organization deny and ask rules remain authoritative.

Each task gets a detached worktree. Original uncommitted changes are excluded;
set depends_on_uncommitted=true when required. Do not automatically stash/commit
user work, edit another task's worktree or delete failed results. Candidate tests
do not replace protected acceptance checks. Worker reports/exit code 0 alone are
insufficient: require succeeded, verification_valid, artifacts_complete and zero
independent verification exit codes; review actual changes and pinned inputs.
Keep contracts, trusted acceptance criteria, integration review and final approval
in the main session. Do not automatically merge/push/delete. Tiny direct fixes
may be cheaper than delegation; explain their scope without claiming worker work.
Follow the project's own instruction files, where present, for project-specific rules.

Wherever this guidance says worker-task, run the pool's own task command (the task_command path printed when the pool starts) instead of a bare worker-task.

Submit tasks with worker-task submit. The owned pool claims queued tasks; do not call worker-task run. Choose model/worker only when needed; otherwise registered role routing and queue load choose them. Use worker-task wait <id> to block without repeated model polling. Labels are display text; only pool/worker IDs prove ownership.

### Native delegation mode: selective

# Selective native delegation

Registered LLM workers remain the default for ordinary research, drafts,
implementation, candidate tests, execution, analysis and routine review.
Native delegation is permitted for fresh-context reviews, difficult
architectural trade-offs, rigorous reasoning/proofs, complex root-cause analysis,
or an explicitly requested stronger independent judgment. Delegate qualifying
independent reasoning/review tasks to native agents when useful without asking
the user to request each agent. Choose the route within this policy; the user
need not name a worker on each task.
Do not classify every task as difficult. Missing permissions, inputs, a gateway
failure or a worker timeout alone do not justify replacing managed execution.

Before spawning native agents, briefly state the reason, narrow scope and
expected output. Keep their count and repeated rounds bounded. Native agents
use the main client's configured account/models; they are not worker tasks
and may consume additional account usage. They are outside the
managed pool's backend admission limit and task result/cancellation interface.

Use native agents for reasoning and review with read-only source access by
instruction. Give them exact input paths/revisions and explicit constraints.
Have them return findings; the main writes requested design/report artifacts.
Do not let native agents edit the original checkout or managed worktrees, alter
Git state, or share implementation files with workers. Product code changes go
through managed tasks with independent validation. Read-only instructions do
not create a separate sandbox; existing host permissions remain authoritative.
Wait for actual completion, report failed/missing reviews, and close agents
when finished. Do not label native reports as worker-task succeeded results.

For a fresh-context review, use a fresh context and pass only explicit review
inputs, not the parent transcript or its conclusions. Do not invent unavailable
tools or claim a fresh-context review without fresh-context delegation.

Native Agent/Task and skills may be used in this mode; Workflow, TeamCreate
and starting another main from Bash stay blocked while the pool is running.
Existing caller deny/ask rules and sandbox settings are not removed, and this
mode does not waive a task's protection or approval rules.
Tool names differ between clients: these rules cover the client's own
subagent, workflow and team features under whatever names it gives them.

### Native delegation mode: off

Native subagents and forked skills are disabled for this session. Use registered LLM workers for delegation; do not launch another main from Bash.

Only the subsection matching the pool's native_agents value applies.

## Check result

```!
"${CLAUDE_PLUGIN_ROOT}/libexec/skill-check" start --session "${CLAUDE_SESSION_ID}" --project "${CLAUDE_PROJECT_DIR}"
```

If the block above is a report that starts with `LOCAL-WORKER START CHECK`, your client ran the check and filled in the dollar-brace names of this file; skip the rest of this paragraph. If it is still a command line, your client (Codex, agy or another client that reads this file as plain text) ran nothing and filled in nothing, so read this file as follows. The plugin folder is the parent of the `skills` folder this file is under (this file is `<plugin folder>/skills/start/SKILL.md`); it holds `libexec/` and `bin/`. Use its path wherever a command or file name here starts with the dollar-brace name CLAUDE_PLUGIN_ROOT. Leave out the `--session` and `--project` options together with their values; the check finds the session by itself. Run every command with the folder the user started this client in as the current folder. The arguments are what follows this skill's name in the user's message, not the placeholder line below. "The Bash tool" means your shell tool, and a timeout of 300000 ms is 300 seconds. In Codex, run every local-worker command (skill-check, llm-probe, llm-worker and the pool's worker-task) outside the sandbox, with escalated permissions: inside the sandbox the session process, the pool state and the servers cannot be reached. Now run the check yourself, as `<plugin folder>/libexec/skill-check start`, and use its output as the check result; with arguments, the command of step 1 is `<plugin folder>/libexec/skill-check start -- <arguments>`.

This check ran without arguments. The arguments given with this skill are on the next line, which is empty when there are none:
$ARGUMENTS

## Procedure

1. If arguments were given, they may consist only of these options: `-w N`, `--workers N`, `--max-workers N`, `-B names`, `--backends names`, `--native-agents selective` or `--native-agents off`, and `--no-probe`. If they contain anything else, such as `;`, `&`, `|`, `$`, a backtick, a quote or a line break, run nothing with them, tell the user which part is not accepted, and stop here. Otherwise run the check again with the Bash tool, as this one command followed by the arguments, and use its output as the check result from here on: `"${CLAUDE_PLUGIN_ROOT}/libexec/skill-check" start --session "${CLAUDE_SESSION_ID}" --project "${CLAUDE_PROJECT_DIR}" --`
2. Show the check result to the user as it is. `UPDATE:` lines say that a newer version of this plugin is published and give the command the user can run in a terminal to get it; point them out, do not run that command yourself, and carry on.
3. If it has an `ERROR:` line, explain it, do not start a pool, and stop here.
4. If it shows `pool: running`, do not start another pool. Tell the user this session is already the main of that pool and use its `task command` as the task_command and the native agents mode on its `pool:` line as native_agents.
5. If you loaded this skill yourself, ask the user once whether to start a local worker pool for this session, yes or no (accept y, n, 예, 아니오), and say in one line what you would delegate. On no, stop here. Skip this question when the user invoked this skill by name (for example by typing `/local-worker:start`) or has already asked in this conversation for the local workers.
6. If it has `WARNING:` lines, tell the user that those variables may point this session at another server, account or model, and ask whether to continue, yes or no (accept y, n, 예, 아니오). On no, stop here.
7. Run each `probe command` line with the Bash tool exactly as printed, one at a time, with a timeout of 300000 ms. Each one sends a few real requests to that server and model. If one fails, show its output, tell the user that a busy server can fail this check, and ask once whether to start the pool anyway, yes or no (accept y, n, 예, 아니오). On no, stop here. Without `probe command` lines, skip this step.
8. Run the `start command` line with the Bash tool exactly as printed. It prints a JSON object; remember `pool_id`, `task_command`, `native_agents` and the workers' servers. If the command fails, show the error and stop; the guidance does not apply.
9. Tell the user in two or three lines which pool started, how many workers on which servers, and that the status and stop skills of this plugin exist, named in the form this client uses to invoke a skill (`/local-worker:status` and `/local-worker:stop` in Claude Code). If the check printed an `unused servers:` line, also say that this pool does not use those registered servers because it has fewer workers than servers, and that `-w` or `-B` changes that. From here on follow the guidance above.
