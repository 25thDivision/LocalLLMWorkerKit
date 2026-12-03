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
