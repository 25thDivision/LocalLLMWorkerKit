"""Plugin-wide hooks for the local-worker plugin.

Runs in every Claude Code, Codex and agy session on a machine where the plugin is
enabled, so it must cost almost nothing in sessions without a pool and must never
break one. It answers in the payload and answer shape of the client that sent the
payload. On any error it prints nothing and exits 0.
"""
import json
from pathlib import Path
import re
import sys

WRAPPERS = {'env', 'exec', 'nohup', 'command', 'time', 'setsid', 'nice', 'timeout'}
SHELLS = {'bash', 'sh', 'zsh'}
AGENTS = ('claude', 'codex', 'agy')
DURATION = re.compile(r'[0-9]+(?:\.[0-9]+)?[smhd]?')


def pool_module():
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'libexec'))
    import _worker_pool
    return _worker_pool


def payload():
    try:
        data = json.loads(sys.stdin.read())
    except (ValueError, OSError):
        return None
    return data if isinstance(data, dict) else None


def live_pools(pool, data):
    """Live pools whose recorded main is the nearest session ancestor of this hook, oldest first.

    The session's folder in the payload tells apart Codex sessions that share one process."""
    cwd = data.get('cwd')
    try:
        who = pool.find_main()
        return pool.pools_for(who, cwd=cwd if isinstance(cwd, str) and cwd else None)
    except Exception:
        return []


def emit(value):
    print(json.dumps(value, ensure_ascii=False))


def agy_payload(data):
    """agy marks every payload with hookEventName; Claude Code and Codex share the other shape."""
    return 'hookEventName' in data


def deny(data, reason):
    if agy_payload(data):
        emit({'decision': 'deny', 'reason': reason})
    else:
        emit({'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny', 'permissionDecisionReason': reason}})


def tool_call(data):
    """(tool name, arguments) in the payload shape of the client that sent it."""
    if agy_payload(data):
        call = data.get('toolCall')
        call = call if isinstance(call, dict) else {}
        name, arguments = call.get('name'), call.get('args')
    else:
        name, arguments = data.get('tool_name'), data.get('tool_input')
    return (name if isinstance(name, str) else ''), (arguments if isinstance(arguments, dict) else {})


def is_assignment(word):
    name, mark, _ = word.partition('=')
    return bool(mark) and name.isidentifier()


def skip_wrapper(name, tokens, i):
    """Index of the first token after a wrapper's options, assignments and duration."""
    while i < len(tokens):
        word = tokens[i]
        if word.startswith('-'):
            i += 1
            if name == 'timeout' and word in ('-s', '--signal', '-k', '--kill-after'):
                i += 1
            elif name == 'nice' and word in ('-n', '--adjustment'):
                i += 1
            elif name == 'env' and word in ('-u', '--unset'):
                i += 1
            continue
        if name == 'timeout' and DURATION.fullmatch(word):
            i += 1
            continue
        if name == 'env' and is_assignment(word):
            i += 1
            continue
        break
    return i


def command_word(tokens):
    """(word, index) of the simple command's command word, skipping assignments and wrappers."""
    i = 0
    while i < len(tokens):
        word = tokens[i]
        if is_assignment(word):
            i += 1
            continue
        if word in WRAPPERS:
            i = skip_wrapper(word, tokens, i + 1)
            continue
        return word, i
    return None, -1


def nested(text):
    """Split out $(...), `...` and (...) bodies; the rest keeps its quoting for tokenizing."""
    inner = []
    out = []
    i = 0
    size = len(text)
    while i < size:
        char = text[i]
        if text.startswith('$(', i):
            depth = 1
            j = i + 2
            while j < size and depth:
                if text[j] == '(':
                    depth += 1
                elif text[j] == ')':
                    depth -= 1
                j += 1
            inner.append(text[i + 2:j - 1] if depth == 0 else text[i + 2:])
            out.append(' ')
            i = j
        elif char == '`':
            j = text.find('`', i + 1)
            if j < 0:
                out.append(text[i:])
                break
            inner.append(text[i + 1:j])
            out.append(' ')
            i = j + 1
        elif char == '(':
            depth = 1
            j = i + 1
            while j < size and depth:
                if text[j] == '(':
                    depth += 1
                elif text[j] == ')':
                    depth -= 1
                j += 1
            inner.append(text[i + 1:j - 1] if depth == 0 else text[i + 1:])
            out.append(' ')
            i = j
        elif char == "'":
            j = text.find("'", i + 1)
            j = size if j < 0 else j + 1
            out.append(text[i:j])
            i = j
        elif char == '"':
            j = i + 1
            while j < size:
                if text[j] == '\\':
                    j += 2
                    continue
                if text[j] == '"':
                    j += 1
                    break
                j += 1
            out.append(text[i:j])
            i = j
        else:
            out.append(char)
            i += 1
    return ''.join(out), inner


def segments(text):
    """Simple commands separated by ; && || | & and newlines, ignoring separators inside quotes."""
    result = []
    current = []
    quote = None
    i = 0
    size = len(text)
    while i < size:
        char = text[i]
        if quote:
            current.append(char)
            if char == quote:
                quote = None
            elif char == '\\' and quote == '"' and i + 1 < size:
                current.append(text[i + 1])
                i += 1
            i += 1
            continue
        if char in ('"', "'"):
            quote = char
            current.append(char)
            i += 1
            continue
        if char in ';\n':
            result.append(''.join(current))
            current = []
            i += 1
            continue
        if char == '&':
            result.append(''.join(current))
            current = []
            i += 2 if text.startswith('&&', i) else 1
            continue
        if char == '|':
            result.append(''.join(current))
            current = []
            i += 2 if text.startswith(('||', '|&'), i) else 1
            continue
        current.append(char)
        i += 1
    result.append(''.join(current))
    return result


def words(segment):
    """Split one simple command into words, removing quotes."""
    result = []
    current = []
    quote = None
    seen = False
    i = 0
    size = len(segment)
    while i < size:
        char = segment[i]
        if quote:
            if char == quote:
                quote = None
            elif char == '\\' and quote == '"' and i + 1 < size:
                current.append(segment[i + 1])
                i += 1
            else:
                current.append(char)
        elif char in ('"', "'"):
            quote = char
            seen = True
        elif char.isspace():
            if current or seen:
                result.append(''.join(current))
                current = []
                seen = False
        else:
            current.append(char)
            seen = True
        i += 1
    if current or seen:
        result.append(''.join(current))
    return result


def starts_main(text, depth=0):
    """True when some simple command in this shell text has an agent session (claude, codex or agy) as its command word."""
    if depth > 5 or not isinstance(text, str):
        return False
    outer, inner = nested(text)
    for piece in inner:
        if starts_main(piece, depth + 1):
            return True
    for segment in segments(outer):
        tokens = words(segment)
        word, at = command_word(tokens)
        if word is None:
            continue
        base = word.rsplit('/', 1)[-1]
        if base in AGENTS:
            return True
        if base in SHELLS and at + 1 < len(tokens):
            rest = tokens[at + 1:]
            for offset, token in enumerate(rest):
                if token == '-c' and offset + 1 < len(rest):
                    if starts_main(rest[offset + 1], depth + 1):
                        return True
                    break
    return False


def pretooluse(data, pool):
    pools = live_pools(pool, data)
    if not pools:
        return
    newest = pools[-1][1]
    name, arguments = tool_call(data)
    if name in ('Workflow', 'TeamCreate'):
        deny(data, 'local-worker: ' + name + " is blocked while this session's worker pool is running. Delegate the work with worker-task, or stop the pool first with the stop skill of the local-worker plugin.")
        return
    if name in ('Agent', 'Task', 'invoke_subagent'):
        if newest.get('native_agents', 'selective') == 'off':
            deny(data, "local-worker: native agents are off for this session's worker pool. Delegate the work with worker-task.")
        return
    if name in ('Bash', 'run_command'):
        command = arguments.get('command')
        if command is None:
            command = arguments.get('CommandLine')
        if isinstance(command, str) and starts_main(command):
            deny(data, 'local-worker: this session is the main of a running worker pool, so starting another agent session (claude, codex or agy) from the shell is blocked. Delegate the work with worker-task, or stop the pool first with the stop skill of the local-worker plugin.')


def session_end(data, pool):
    if data.get('reason') == 'clear':
        return
    folders = []
    for folder, _ in live_pools(pool, data):
        folders.append(folder)
    session_id = data.get('session_id')
    if isinstance(session_id, str) and session_id:
        for folder, manifest in pool.stored_pools():
            if folder in folders or (folder / 'STOP').exists():
                continue
            if manifest.get('session_id') == session_id:
                folders.append(folder)
    for folder in folders:
        try:
            pool.stop(folder)
        except (OSError, ValueError, KeyError):
            pass


def session_start(data, pool):
    # A subagent's conversation in agy names another conversation as its root; only the user's own conversation is asked.
    root_id = data.get('rootConversationId')
    if root_id and root_id != data.get('conversationId'):
        return
    pools = live_pools(pool, data)
    if not pools:
        return
    info = pools[-1][1]
    if info.get('kind') == 'codex':
        # Codex ends the session when a conversation is cleared and gives no reason that tells the two
        # apart, so its pool does not outlive a clear: stop it here as well and say so, without asking.
        for folder, _ in pools:
            try:
                pool.stop(folder)
            except (OSError, ValueError, KeyError):
                pass
        emit({'systemMessage': 'local-worker: the worker pool was stopped because the conversation was cleared; start it again with the start skill of the local-worker plugin.'})
        return
    root = Path(__file__).resolve().parent.parent
    pool_id = info['pool_id']
    task_command = info.get('task_command') or str(root / 'bin/llm-worker')
    if info.get('native_agents', 'selective') == 'off':
        mode = 'Native delegation mode: off. Native subagents and forked skills are disabled for this session. Use registered LLM workers for delegation; do not launch another main from Bash.'
    else:
        mode = 'Native delegation mode: selective. Also read ' + str(root / 'prompts/native-agents.md') + ' and follow it.'
    context = (
        'local-worker: this session still owns a running worker pool (pool ' + pool_id + ', '
        + str(len(info.get('workers', []))) + " workers). The delegation guidance is not in this conversation's context.\n"
        'In your first response, before doing anything else, ask the user once whether this session should keep acting as the main of that worker pool. Accept yes or no in any form (yes, no, y, n, 예, 아니오).\n'
        'If the answer is yes: read ' + str(root / 'prompts/orchestrator.md') + ' and follow it for the rest of the session. '
        + mode + ' Submit tasks with ' + task_command + ' and do not call worker-task run. Do not ask again.\n'
        'If the answer is no: run `' + str(root / 'bin/llm-worker') + ' pool stop --pool ' + pool_id + '` and continue as an ordinary session.'
    )
    if agy_payload(data):
        emit({'injectSteps': [{'systemMessage': {'systemMessage': context}}]})
        return
    message = 'local-worker: worker pool ' + pool_id[-8:] + ' is still running; this session will ask whether to keep using it.'
    emit({'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': context}, 'systemMessage': message})


def run():
    if len(sys.argv) < 2:
        return
    event = sys.argv[1]
    if event not in ('pretooluse', 'session-start', 'session-end'):
        return
    data = payload()
    if data is None:
        return
    pool = pool_module()
    if event == 'pretooluse':
        pretooluse(data, pool)
    elif event == 'session-end':
        session_end(data, pool)
    else:
        session_start(data, pool)


def main():
    try:
        run()
    except Exception:
        pass


if __name__ == '__main__':
    main()
