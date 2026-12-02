"""One-screen view of owned pools, their tasks and the requests waiting on the server. Reads local records only."""
import argparse
import datetime
import json
import os
from pathlib import Path
import re
import shutil
import time
import unicodedata
from urllib.parse import urlsplit
from _backends import load
from _worker_pool import alive, identity, owned, project_limit

ACTIVE = ('running', 'verifying')
FINISHED = (('succeeded', 'ok'), ('failed', 'failed'), ('cancelled', 'cancelled'), ('interrupted', 'interrupted'))
WAITING = ('slot wait', 'queued', 'blocked')
ORDER = ('server', 'receiving', 'tool', 'running', 'verifying', *WAITING)
REQUEST = b'{"type":"api-request"'


def read(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def living(who):
    """Task records carry extra identity fields, so compare only what names the process."""
    now = identity(who.get('pid', 0)) if isinstance(who, dict) else None
    return bool(now) and all(str(who.get(key)) == str(now[key]) for key in ('pid', 'start', 'boot'))


def since_last_request(record, limit=16 << 20):
    """Entries of a session record from its newest model request on; read from the end, records grow large."""
    with record.open('rb') as stream:
        size, take = stream.seek(0, 2), 1 << 16
        while True:
            stream.seek(max(0, size - take))
            data = stream.read()
            at = data.rfind(b'\n' + REQUEST)
            if at >= 0 or take >= size or take >= limit:
                break
            take *= 4
    if at < 0 and not (take >= size and data.startswith(REQUEST)):
        return []
    entries = []
    for line in data[at + 1:].splitlines():
        try:
            entries.append(json.loads(line))
        except ValueError:  # the last line may still be being written
            pass
    return entries


def request_phase(state):
    """What a running worker is doing and when its open request was sent: server, receiving or tool.

    This reads the worker's Claude Code session record, whose layout is internal to that CLI;
    anything unexpected is reported as plain running with no time instead of a guess.
    """
    unknown = ('running', None)
    child = state.get('child')
    if not living(child):
        return unknown
    try:
        raw = Path('/proc', str(child['pid']), 'environ').read_bytes().decode(errors='replace')
        env = dict(item.split('=', 1) for item in raw.split('\0') if '=' in item)
        config = Path(env.get('CLAUDE_CONFIG_DIR') or Path(env['HOME']) / '.claude')
        folder = config / 'projects' / re.sub('[^A-Za-z0-9]', '-', state['worktree'])
        entries = since_last_request(max(folder.glob('*.jsonl'), key=lambda path: path.stat().st_mtime))
        if not entries:
            return unknown
        request, blocks, pending = entries[0], 0, set()
        for entry in entries[1:]:
            content = (entry.get('message') or {}).get('content')
            if entry.get('isSidechain') or not isinstance(content, list):
                continue
            parts = [part for part in content if isinstance(part, dict)]
            if entry.get('type') == 'assistant' and entry.get('requestRef', request['id']) == request['id']:
                blocks += 1
                pending.update(part.get('id') for part in parts if part.get('type') == 'tool_use')
            elif entry.get('type') == 'user':
                pending.difference_update(part.get('tool_use_id') for part in parts if part.get('type') == 'tool_result')
        sent = datetime.datetime.fromisoformat(request['timestamp'].replace('Z', '+00:00')).timestamp()
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return unknown
    # No finished block yet: queued on the server or still generating the first one; the record cannot tell which.
    return ('tool' if pending else 'receiving' if blocks else 'server', sent)


def target(state):
    """Where a task's requests go: the last two octets of the server address, then the model."""
    url = state.get('backend_url')
    if not url and state.get('backend'):  # recorded when the run starts; a queued task only names its server
        try:
            url = load(state['backend'], state.get('profile') or '')['url']
        except (OSError, ValueError, KeyError):
            url = ''
    try:
        host = urlsplit(url or '').hostname or ''
    except ValueError:
        host = ''
    if re.fullmatch(r'\d+(\.\d+){3}', host):
        host = '.'.join(host.split('.')[2:])
    return ':'.join(part for part in (host, state.get('model') or '') if part)


def collect(everything=False, now=None):
    """Plain data for render(): one entry per pool with its unfinished tasks."""
    now = time.time() if now is None else now
    result, used = [], {}
    for pool in sorted(owned(), key=lambda p: (Path(p['project']).name.lower(), p['created_at'])):
        workers = pool['workers']
        live = any(w['alive'] for w in workers)
        if not (live or everything):
            continue
        labels = {w['worker_id']: w['label'] for w in workers}
        waiting_slot = {w['task_id'] for w in workers if w['alive'] and w['status'] == 'waiting_project'}
        tasks, finished = [], {}
        for path in Path(pool['state_dir']).glob('t-*/state.json'):
            state = read(path)
            if not isinstance(state, dict) or 'state' not in state:
                continue
            name = state['state']
            if name not in ACTIVE and name != 'queued':
                finished[name] = finished.get(name, 0) + 1
                continue
            if name in ACTIVE and not living(state.get('runner')):
                continue  # a record left behind by a runner that died; it holds no slot
            wait = None
            if name == 'running':
                name, sent = request_phase(state)
                wait = now - sent if name == 'server' and sent else None
            elif name == 'queued':
                name = 'blocked' if state.get('reason') == 'uncommitted_dependency' else 'slot wait' if state.get('task_id') in waiting_slot else 'queued'
            since = state.get('started_at') if state['state'] in ACTIVE else state.get('created_at')
            spec = read(path.parent / 'spec.json') or {}
            tasks.append({'id': state.get('task_id', path.parent.name), 'worker': labels.get(state.get('worker_id'), '-'),
                          'state': name, 'wait': wait, 'time': now - since if since else None, 'model': target(state),
                          'role': state.get('role') or spec.get('role') or '', 'purpose': ' '.join(str(spec.get('purpose', '')).split())})
        if live:
            used[pool['project']] = used.get(pool['project'], 0) + sum(t['state'] not in WAITING for t in tasks)
        main = pool.get('main_process')
        result.append({'id': pool['pool_id'], 'project': pool['project'], 'kind': pool['kind'],
                       'main': 'unknown' if main is None else 'alive' if alive(main) else 'gone',
                       'up': now - pool['created_at'], 'workers': sum(w['alive'] for w in workers),
                       'tasks': sorted(tasks, key=lambda t: (ORDER.index(t['state']), -(t['time'] or 0))), 'finished': finished})
    try:
        limit = project_limit()
    except (OSError, ValueError):
        limit = None
    for pool in result:
        pool['slots'] = (used.get(pool['project'], 0), limit)
    return result


def span(seconds):
    if seconds is None:
        return ''
    seconds = max(0, int(seconds))
    if seconds < 60:
        return str(seconds) + 's'
    if seconds < 3600:
        return '%dm%02ds' % divmod(seconds, 60)
    if seconds < 86400:
        return '%dh%02dm' % divmod(seconds // 60, 60)
    return '%dd%02dh' % divmod(seconds // 3600, 24)


def cells(text):
    """Terminal columns a string occupies; Korean and other wide characters take two."""
    return sum(2 if unicodedata.east_asian_width(c) in 'WF' else 0 if unicodedata.combining(c) else 1 for c in text)


def clip(text, limit):
    if cells(text) <= limit:
        return text
    kept, room = '', max(0, limit - 1)
    for c in text:
        if cells(kept + c) > room:
            break
        kept += c
    return kept + '…'


def table(rows, right=(), width=0, optional=()):
    """Aligned columns under a header row; the last column takes what is left of the terminal width.

    A narrow terminal loses optional columns, given in order as (header, room the last column needs to keep it).
    """
    def room():
        sizes = [max(cells(row[i]) for row in rows) for i in range(len(rows[0]))]
        return sizes, width - sum(sizes[:-1]) - 2 * (len(sizes) - 1)
    sizes, left = room()
    for name, needed in optional:
        if width and left < needed and name in rows[0]:
            at = rows[0].index(name)
            rows = [row[:at] + row[at + 1:] for row in rows]
            sizes, left = room()
    lines = []
    for row in rows:
        parts = []
        for i, text in enumerate(row[:-1]):
            pad = ' ' * (sizes[i] - cells(text))
            parts.append(pad + text if rows[0][i] in right else text + pad)
        parts.append(clip(row[-1], max(left, 4)) if width else row[-1])
        lines.append('  '.join(parts).rstrip())
    return lines


def render(pools, ids=False, width=0):
    if not pools:
        return ['No live pools. Use --all to include stopped ones.']
    shared = [pool['project'] for pool in pools if pool['workers']]

    def project(pool):
        # Task rows of two live pools on one project are told apart by their main.
        return Path(pool['project']).name + ('/' + pool['kind'] if shared.count(pool['project']) > 1 else '')
    summary = [['PROJECT', 'MAIN', 'AGE', 'WORKERS', 'SLOTS', 'QUEUED', *(['POOL'] if ids else []), 'FINISHED']]
    work = [['PROJECT', 'WORKER', 'STATE', 'WAIT', 'TIME', 'MODEL', 'ROLE', *(['ID'] if ids else []), 'TASK']]
    notes, counts, longest = [], {}, 0
    for pool in pools:
        tasks = pool['tasks']
        busy = sum(t['state'] not in WAITING for t in tasks)
        used, limit = pool['slots']
        done = ', '.join(str(pool['finished'][key]) + ' ' + word for key, word in FINISHED if pool['finished'].get(key))
        summary.append([Path(pool['project']).name, pool['kind'] + (' (main ' + pool['main'] + ')' if pool['workers'] and pool['main'] != 'alive' else ''), span(pool['up']),
                        str(busy) + '/' + str(pool['workers']) if pool['workers'] else 'stopped',
                        str(used) + '/' + ('?' if limit is None else str(limit)) if pool['workers'] else '-',
                        str(len(tasks) - busy),
                        *([pool['id']] if ids else []), done or '-'])
        if pool['main'] == 'gone' and pool['workers']:
            notes.append('! ' + project(pool) + ': the main is gone but ' + str(pool['workers']) + ' workers are alive. Stop them: llm-worker stop ' + pool['id'])
        for task in tasks:
            counts[task['state']] = counts.get(task['state'], 0) + 1
            longest = max(longest, task['wait'] or 0)
            work.append([project(pool), task['worker'], task['state'], span(task['wait']), span(task['time']), task['model'], task['role'],
                         *([task['id']] if ids else []), task['purpose']])
    lines = table(summary, right=('AGE', 'WORKERS', 'SLOTS', 'QUEUED'), width=width, optional=(('AGE', 20), ('QUEUED', 20))) + notes + ['']
    # With one pool the project is already on the line above; the model goes last, only when nothing else fits.
    narrow = ([('PROJECT', 20)] if len(pools) == 1 else []) + [('ROLE', 20), ('TIME', 20), ('MODEL', 8)]
    lines += table(work, right=('WAIT', 'TIME'), width=width, optional=narrow) if len(work) > 1 else ['No running or queued tasks.']
    waiting, receiving, unknown = counts.get('server', 0), counts.get('receiving', 0), counts.get('running', 0)
    detail = [str(waiting) + ' waiting', str(receiving) + ' receiving'] + ([str(unknown) + ' unknown'] if unknown else [])
    lines += ['', 'Requests in flight: ' + str(waiting + receiving) + ' (' + ', '.join(detail) + ')'
              + (', longest wait ' + span(longest) if waiting else '')]
    return lines


def main():
    parser = argparse.ArgumentParser(prog='llm-worker status', description=__doc__)
    parser.add_argument('--all', action='store_true', help='include pools whose workers have stopped')
    parser.add_argument('--ids', action='store_true', help='show pool and task IDs')
    args = parser.parse_args()
    # Piped output keeps full text; a terminal (or watch, which exports COLUMNS) clips the task column.
    print('\n'.join(render(collect(args.all), args.ids, shutil.get_terminal_size((0, 0)).columns)))


if __name__ == '__main__':
    main()
