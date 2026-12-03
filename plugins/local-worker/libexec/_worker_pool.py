"""Owned local worker pools; execution/locking/verification remain in worker-task."""
import argparse
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid
from _backends import atomic, catalog, choose, conf_dir, env_file, load
BIN = Path(__file__).resolve().parent
TERMINAL = {'succeeded', 'failed', 'cancelled', 'interrupted'}
CLIENTS = ('claude', 'codex', 'agy')
SANDBOX_HELPER = 'codex-linux-sandbox'

def home():
    return Path(os.environ.get('LLM_POOL_HOME', str(Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state')) / 'local-worker/pools'))).expanduser().resolve()

def project_limit():
    """Managed tasks one project may run at once, shared by all of its pools (LLM_PROJECT_PARALLEL in the env file)."""
    value = env_file(conf_dir() / 'env').get('LLM_PROJECT_PARALLEL', '3')
    if not value.isdigit() or not 1 <= int(value) <= 32:
        raise ValueError('LLM_PROJECT_PARALLEL must be in [1, 32]')
    return int(value)

def identity(pid):
    try:
        start = Path('/proc', str(pid), 'stat').read_text().split(') ', 1)[1].split()[19]
        return {'pid': pid, 'start': start, 'boot': Path('/proc/sys/kernel/random/boot_id').read_text().strip()}
    except (OSError, IndexError):
        return None

def alive(who):
    return isinstance(who, dict) and who == identity(who.get('pid', 0))

def manifest(folder):
    folder = Path(folder).resolve()
    data = json.loads((folder / 'pool.json').read_text())
    if data['owner_uid'] != os.getuid() or folder != home() / data['pool_id']:
        raise ValueError('pool is not owned by this user or registry')
    return data

def repository_root(project):
    project=Path(project).resolve()
    environment={k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
    try:
        return Path(subprocess.check_output(['git','-C',str(project),'rev-parse','--show-toplevel'],env=environment,stderr=subprocess.PIPE,text=True).strip()).resolve()
    except subprocess.CalledProcessError:
        raise ValueError('managed pools require a Git project')


def default_backends():
    """Servers a pool uses when none are named: 'name' or 'name:weight' entries in the pool-backends file."""
    path = conf_dir() / 'pool-backends'
    return path.read_text().replace(',', ' ').split() if path.is_file() else []

def weighted(entries):
    """Split 'name:weight' entries; a weight replaces that server's max_parallel when workers are shared out."""
    names, weights = [], {}
    for entry in entries:
        name, mark, weight = entry.partition(':')
        if mark:
            if not weight.isdigit() or not 1 <= int(weight) <= 32:
                raise ValueError('backend weight must be in [1, 32]')
            weights[name] = int(weight)
        names.append(name)
    return names, weights

def pool_servers():
    """'name' or 'name:weight' entries a pool uses when no server and no profile is named: the pool-backends file, else the settings layout's server, else every registered server."""
    entries = default_backends()
    if entries:
        return entries
    if (conf_dir() / 'gateway.env').is_file():
        return [choose()[0]]
    names = [server['name'] for server in catalog()]
    if not names:
        raise ValueError('no server is registered; register one with llm-backend add NAME --url URL --model MODEL')
    return names

def pool_selection(entries, count, named=False):
    """(servers, weights, unused): the servers a pool with count workers uses, from 'name' or
    'name:weight' entries. Servers named for this pool are all kept and raise when they outnumber
    its workers; servers it was not named keeps only its count heaviest of them, each weighted by
    its entry weight or its max_parallel, in listed order; the lighter ones are unused."""
    servers, weights = weighted(entries)
    unused = []
    if len(servers) > count:
        if named:
            raise ValueError('increase workers/max-workers to cover all selected backends')
        heaviest = sorted(servers, key=lambda b: -weights.get(b, load(b).get('max_parallel', 2)))[:count]
        unused = [b for b in servers if b not in heaviest]
        servers = [b for b in servers if b in heaviest]
    return servers, weights, unused

def create(project, kind, count, backends, models, profiles, labels, tag, maximum=8):
    project = repository_root(project)
    if not project.is_dir():
        raise ValueError('project directory missing')
    named = bool(backends or profiles)
    if not backends:
        backends = [choose(profiles[0])[0]] if profiles else pool_servers()
    if count == 'auto':
        count = min(maximum, project_limit())
    else:
        count = int(count)
    if not 1 <= count <= 32:
        raise ValueError('workers must be auto or 1..32')
    if len(labels) > count:
        raise ValueError('more worker labels than workers')
    for value in [tag, *labels]:
        if len(value) > 256 or any((ord(c) < 32 for c in value)):
            raise ValueError('labels must be single-line text up to 256 characters')
    backends, weights, _ = pool_selection(backends, count, named)
    for backend in backends:
        load(backend)
    for values in (models, profiles):
        if values and len(values) not in (1, count):
            raise ValueError('provide one backend/model/profile or one per worker')
    root = home()
    if root == project or project in root.parents:
        raise ValueError('pool state must be outside the original checkout')
    pool_id = 'p-' + uuid.uuid4().hex
    folder = root / pool_id
    folder.mkdir(parents=True, mode=448)
    (folder / 'tasks').mkdir(mode=448)
    (folder / 'workers').mkdir(mode=448)
    slots = []
    allocation = list(backends)
    while len(allocation) < count:
        # max_parallel only weights how workers are shared between servers; execution is capped per project.
        selected = max(dict.fromkeys(backends), key=lambda b: weights.get(b, load(b).get('max_parallel', 2)) / (allocation.count(b) + 1))
        allocation.append(selected)
    for i in range(count):
        backend = allocation[i]
        model = models[i % len(models)] if models else None
        profile = profiles[i % len(profiles)] if profiles else ''
        if model:
            choose(profile, backend, model)
        slots.append({'worker_id': 'w-' + uuid.uuid4().hex[:12], 'label': labels[i] if i < len(labels) else 'llm-worker-' + str(i + 1), 'backend': backend, 'model': model, 'profile': profile})
    data = {'pool_id': pool_id, 'owner_uid': os.getuid(), 'project': str(project), 'kind': kind, 'label': tag, 'created_at': time.time(), 'workers': slots, 'state_dir': str(folder / 'tasks'), 'task_command': str(folder / 'worker-task'), 'tmux_session': 'local-worker-' + pool_id[2:14]}
    routing = {'LLM_POOL_DIR': str(folder), 'LLM_TASK_HOME': data['state_dir'], 'LLM_POOL_HOME': str(home()), 'LLM_WORKER_CONF_DIR': os.environ['LLM_WORKER_CONF_DIR']}
    command = folder / 'worker-task'
    command.write_text('#!/usr/bin/env python3\nimport os,sys\nos.environ.update(' + repr(routing) + ')\nos.execv(' + repr(str(BIN / 'worker-task')) + ',["worker-task",*sys.argv[1:]])\n')
    command.chmod(448)
    atomic(folder / 'pool.json', data)
    return (folder, data)

def route_spec(raw, state_dir):
    folder = Path(os.environ['LLM_POOL_DIR'])
    data = manifest(folder)
    if Path(state_dir).resolve() != Path(data['state_dir']) or Path(raw.get('repository', '.')).resolve() != Path(data['project']):
        raise ValueError('task must use its owned pool project and state directory')
    role = raw.get('role', 'implementer')
    candidates = []
    loads = {w['worker_id']: 0 for w in data['workers']}
    for path in Path(data['state_dir']).glob('t-*/state.json'):
        saved = json.loads(path.read_text())
        if saved['state'] in {'queued', 'running', 'verifying'} and saved.get('worker_id') in loads:
            loads[saved['worker_id']] += 1
    for slot in data['workers']:
        if raw.get('worker_id') and raw['worker_id'] != slot['worker_id']:
            continue
        if raw.get('backend') and raw['backend'] != slot['backend']:
            continue
        if 'profile' in raw and raw['profile'] != slot['profile']:
            continue
        if raw.get('model') and slot['model'] and (raw['model'] != slot['model']):
            continue
        try:
            backend, _, model = choose(slot['profile'], slot['backend'], raw.get('model') or slot['model'], role)
        except (ValueError, OSError):
            continue
        candidates.append((loads[slot['worker_id']], slot, backend, model['id']))
    if not candidates:
        raise ValueError('no owned worker has a registered model for this task; configure backend/model/roles')
    _, slot, backend, model = min(candidates, key=lambda item: item[0])
    return dict(raw, worker_id=slot['worker_id'], backend=backend, model=model, profile=slot['profile'])

def owned():
    result = []
    for folder in sorted(home().glob('p-*')):
        try:
            data = manifest(folder)
            workers = []
            for slot in data['workers']:
                path = folder / 'workers' / (slot['worker_id'] + '.json')
                status = json.loads(path.read_text()) if path.is_file() else {}
                workers.append(dict(slot, owned=True, alive=alive(status.get('process')), status=status.get('state', 'not_started'), task_id=status.get('task_id')))
            result.append(dict(data, owned=True, workers=workers))
        except (OSError, ValueError, KeyError):
            continue
    return result

def stop(folder):
    data = manifest(folder)
    (Path(folder) / 'STOP').touch(mode=384)
    for slot in data['workers']:
        path = Path(folder) / 'workers' / (slot['worker_id'] + '.json')
        try:
            who = json.loads(path.read_text()).get('process')
            if alive(who):
                os.kill(who['pid'], signal.SIGTERM)
        except (OSError, ValueError):
            pass

class MainNotFound(ValueError):
    pass

class MainInSandbox(MainNotFound):
    pass

def process_info(pid):
    """Command name and parent pid from /proc; comm may contain spaces and parentheses."""
    try:
        head, _, rest = Path('/proc', str(pid), 'stat').read_text().rpartition(')')
        return head.partition('(')[2], int(rest.split()[1])
    except (OSError, IndexError, ValueError):
        return None, 0

def command_name(pid):
    try:
        argv = Path('/proc', str(pid), 'cmdline').read_bytes().split(b'\0')
        return os.path.basename(os.fsdecode(argv[0])) if argv and argv[0] else ''
    except OSError:
        return ''

def session_name(pid):
    """claude, codex or agy when this process is a session of one of them, else ''."""
    comm, _ = process_info(pid)
    if comm in CLIENTS:
        return comm
    name = command_name(pid)
    return name if name in CLIENTS else ''

def ancestors():
    """(comm, pid) of each ancestor of this process, nearest first."""
    chain = []
    current = os.getppid()
    seen = set()
    while current > 0 and current not in seen:
        seen.add(current)
        comm, ppid = process_info(current)
        if comm is None:
            break
        chain.append((comm, current))
        if ppid <= 0:
            break
        current = ppid
    return chain

def find_main(pid=None):
    """Identity of the session (claude, codex or agy) this command belongs to: explicit pid, CLAUDE_PID, then the nearest session ancestor."""
    if pid is not None:
        who = identity(pid)
        if who is None:
            raise MainNotFound('main process not found (pid ' + str(pid) + ' is not running)')
        return who
    hint = os.environ.get('CLAUDE_PID', '')
    if hint.isdigit():
        who = identity(int(hint))
        if who is not None:
            return who
    current = os.getppid()
    seen = set()
    # Process 1 is looked at too: inside the Codex sandbox it is the helper, and in a container it can be the session.
    while current > 0 and current not in seen:
        seen.add(current)
        comm, ppid = process_info(current)
        if comm is None:
            break
        name = command_name(current)
        if name == SANDBOX_HELPER:
            # Codex runs shell commands in its own PID namespace: the helper is not the session and the real one is invisible.
            raise MainInSandbox('the Codex sandbox hides the real session process; run the command again outside the Codex sandbox with escalated permissions')
        if comm in CLIENTS or name in CLIENTS:
            who = identity(current)
            if who is not None:
                return who
        current = ppid
    raise MainNotFound('main process not found')

def pool_items(value):
    return [item.strip() for item in value.split(',') if item.strip()]

def stored_pools():
    """(folder, pool.json data) for every pool this user owns."""
    result = []
    for folder in sorted(home().glob('p-*')):
        try:
            result.append((folder, manifest(folder)))
        except (OSError, ValueError, KeyError):
            continue
    return result

def inside(folder, project):
    """True when folder (default: the current folder) is the project folder or lies under it."""
    try:
        here = (Path(folder) if folder else Path.cwd()).resolve()
    except OSError:
        return False
    project = Path(project)
    return here == project or project in here.parents

def pools_for(who, project=None, cwd=None):
    """Owned pools without a STOP file whose recorded main is who, optionally limited to one project.

    Codex can run the commands of all its sessions under one long-lived process, so the process alone
    does not tell its sessions apart: a Codex pool is this session's pool only when cwd (default: the
    current folder) is inside the pool's project. Sessions in one project share that project's pool."""
    result = []
    for folder, data in stored_pools():
        if (folder / 'STOP').exists() or data.get('main_process') != who:
            continue
        if data.get('kind') == 'codex' and not inside(cwd, data.get('project', '')):
            continue
        if project is not None and data.get('project') != str(project):
            continue
        result.append((folder, data))
    return sorted(result, key=lambda item: item[1].get('created_at', 0))

def pool_result(folder, data, reused):
    return dict(data, pool_dir=str(folder), reused=reused)

def launch_workers(folder, data):
    """Start one detached server per slot and wait until each has reported in."""
    env = dict(os.environ, LLM_POOL_DIR=str(folder), LLM_TASK_HOME=data['state_dir'])
    running = {}
    for slot in data['workers']:
        worker_id = slot['worker_id']
        with (folder / 'workers' / (worker_id + '.console.log')).open('a') as stream:
            running[worker_id] = subprocess.Popen([str(BIN / 'llm-worker'), 'serve', '--pool-dir', str(folder), '--worker-id', worker_id], cwd=data['project'], env=env, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream, start_new_session=True)
    deadline = time.monotonic() + 15
    while True:
        ready = 0
        for worker_id, process in running.items():
            path = folder / 'workers' / (worker_id + '.json')
            status = {}
            if path.is_file():
                try:
                    status = json.loads(path.read_text())
                except (OSError, ValueError):
                    status = {}
            if alive(status.get('process')):
                ready += 1
            elif process.poll() is not None:
                raise ValueError('worker ' + worker_id + ' exited before reporting in; see its console log')
        if ready == len(running):
            return
        if time.monotonic() > deadline:
            raise ValueError('workers did not report in within 15 seconds')
        time.sleep(0.1)

def pool_start(args):
    who = find_main(args.main_pid)
    kind = session_name(who['pid']) or 'claude'
    project = repository_root(args.project)
    matches = pools_for(who, project, project)
    if matches:
        folder, data = matches[-1]
        print(json.dumps(pool_result(folder, data, True), ensure_ascii=False))
        return 0
    if not 1 <= args.max_workers <= 32:
        raise ValueError('max-workers must be in [1, 32]')
    folder, data = create(args.project, kind, args.workers, pool_items(args.backends), pool_items(args.models), pool_items(args.profiles), args.label, args.tag, args.max_workers)
    data.update(main_process=who, session_id=args.session_id, native_agents=args.native_agents)
    atomic(folder / 'pool.json', data)
    try:
        launch_workers(folder, data)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        stop(folder)
        raise
    print(json.dumps(pool_result(folder, data, False), ensure_ascii=False))
    return 0

def pool_show(args):
    matches = pools_for(find_main(args.main_pid))
    if not matches:
        print('llm-worker pool: no running pool for this main process', file=sys.stderr)
        return 1
    folder, data = matches[-1]
    print(json.dumps(pool_result(folder, data, False), ensure_ascii=False))
    return 0

def pool_stop(args):
    if args.pool:
        folder = home() / args.pool
        data = manifest(folder)
        stop(folder)
        print(json.dumps({'stopped': [data['pool_id']]}, ensure_ascii=False))
        return 0
    matches = pools_for(find_main(args.main_pid))
    for folder, _ in matches:
        stop(folder)
    print(json.dumps({'stopped': [data['pool_id'] for _, data in matches]}, ensure_ascii=False))
    return 0

def movable(folder, data, backend):
    """Slots on backend that may change server: idle, serving, no fixed model, no live task."""
    busy = set()
    for path in Path(data['state_dir']).glob('t-*/state.json'):
        saved = json.loads(path.read_text())
        if saved.get('state') in {'queued', 'running', 'verifying'}:
            busy.add(saved.get('worker_id'))
    result = []
    for slot in data['workers']:
        if slot['backend'] != backend or slot.get('model') or slot['worker_id'] in busy:
            continue
        path = Path(folder) / 'workers' / (slot['worker_id'] + '.json')
        try:
            status = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if status.get('state') == 'idle' and alive(status.get('process')):
            result.append(slot)
    return result

def pool_move(args):
    source, target, count = args.source, args.target, args.count
    if source == target:
        raise ValueError('--from and --to must name different servers')
    if not 1 <= count <= 32:
        raise ValueError('count must be in [1, 32]')
    load(target)
    if args.pool:
        folder = home() / args.pool
    else:
        matches = pools_for(find_main(args.main_pid))
        if not matches:
            raise ValueError('no running pool for this main process')
        folder = matches[-1][0]
    manifest(folder)
    lock = (folder / 'move.lock').open('a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = manifest(folder)
        if (folder / 'STOP').exists():
            raise ValueError('pool is stopping')
        chosen = movable(folder, data, source)[:count]
        if len(chosen) < count:
            print('llm-worker pool: only ' + str(len(chosen)) + ' worker(s) on ' + source + ' can move', file=sys.stderr)
            return 1
        now = time.time()
        moves = data.setdefault('moves', [])
        moved = []
        for slot in chosen:
            moves.append({'at': now, 'worker_id': slot['worker_id'], 'from': source, 'to': target})
            slot['backend'] = target
            moved.append({'worker_id': slot['worker_id'], 'label': slot['label'], 'from': source, 'to': target})
        atomic(folder / 'pool.json', data)
    finally:
        lock.close()
    counts = {}
    for slot in data['workers']:
        counts[slot['backend']] = counts.get(slot['backend'], 0) + 1
    print(json.dumps({'pool_id': data['pool_id'], 'moved': moved, 'workers': counts}, ensure_ascii=False))
    return 0

@contextlib.contextmanager
def admission(project):
    """One of the project's slots; every pool on that checkout shares them, other projects have their own."""
    limit = project_limit()
    folder = home().parent / 'project-locks' / hashlib.sha256(project.encode()).hexdigest()
    folder.mkdir(parents=True, exist_ok=True, mode=448)
    acquired = None
    for i in range(limit):
        stream = (folder / str(i)).open('a')
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = stream
            break
        except BlockingIOError:
            stream.close()
    try:
        yield acquired
    finally:
        if acquired:
            acquired.close()

def serve(folder, worker_id, once=False):
    folder = Path(folder).resolve()
    data = manifest(folder)
    slot = next((x for x in data['workers'] if x['worker_id'] == worker_id), None)
    if slot is None:
        raise ValueError('worker does not belong to this pool')
    lock = (folder / 'workers' / (worker_id + '.lock')).open('a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise ValueError('worker already serving')
    halted = []
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, lambda *_: halted.append(True))
    watch = {'due': 0.0, 'gone': False}

    def stopping():
        """A stop request, or a recorded main that died without one (closed terminal, kill -9)."""
        if halted or (folder / 'STOP').exists():
            return True
        if not watch['gone'] and time.monotonic() >= watch['due']:
            watch['due'] = time.monotonic() + 2
            try:
                who = manifest(folder).get('main_process')
            except (OSError, ValueError, KeyError):
                who = None
            watch['gone'] = who is not None and not alive(who)
            if watch['gone']:
                print('MAIN GONE; stopping', flush=True)
        return watch['gone']
    output = folder / 'workers' / (worker_id + '.json')
    who = identity(os.getpid())

    def status(state, task=None):
        atomic(output, dict(process=who, state=state, task_id=task, updated_at=time.time()))
    print('[owned ' + data['pool_id'][-8:] + '] ' + slot['label'] + ' / ' + worker_id + ' / ' + slot['backend'] + ' / ' + (slot['model'] or 'role-auto'), flush=True)
    status('idle')
    try:
        while not stopping():
            candidates = []
            for path in (folder / 'tasks').glob('t-*/state.json'):
                state = json.loads(path.read_text())
                if state['state'] == 'queued' and state.get('worker_id') == worker_id and (state.get('reason') != 'uncommitted_dependency'):
                    candidates.append((state['created_at'], state['task_id']))
            if not candidates:
                if once:
                    break
                time.sleep(0.15)
                continue
            task = min(candidates)[1]
            with admission(data['project']) as granted:
                if not granted:
                    status('waiting_project', task)
                    time.sleep(0.15)
                    continue
                status('running', task)
                print('RUN ' + task, flush=True)
                log = folder / 'workers' / (task + '.runner.log')
                env = dict(os.environ, LLM_TASK_HOME=data['state_dir'])
                env.pop('LLM_POOL_DIR', None)
                with log.open('a') as stream:
                    child = subprocess.Popen([str(BIN / 'worker-task'), 'run', task], env=env, stdout=stream, stderr=subprocess.STDOUT, pass_fds=(granted.fileno(),))
                    while child.poll() is None:
                        if stopping():
                            subprocess.run([str(BIN / 'worker-task'), 'cancel', task], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                        time.sleep(0.1)
                    state = json.loads((folder / 'tasks' / task / 'state.json').read_text())
                print(state['state'].upper() + ' ' + task + ' ' + str(state.get('reason') or ''), flush=True)
                status('idle')
            if once:
                break
    finally:
        status('stopped')
        lock.close()

def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='command', required=True)
    s = sub.add_parser('serve')
    s.add_argument('--pool-dir', type=Path, required=True)
    s.add_argument('--worker-id', required=True)
    s.add_argument('--once', action='store_true')
    sub.add_parser('list')
    s = sub.add_parser('stop')
    s.add_argument('pool_id')
    pools = sub.add_parser('pool')
    commands = pools.add_subparsers(dest='pool_command', required=True)
    s = commands.add_parser('start')
    s.add_argument('-C', '--project', default='.')
    s.add_argument('-w', '--workers', default='auto')
    s.add_argument('--max-workers', type=int, default=8)
    s.add_argument('-B', '--backends', default='')
    s.add_argument('--models', default='')
    s.add_argument('-P', '--profiles', default='')
    s.add_argument('--label', action='append', default=[])
    s.add_argument('--tag', default='')
    s.add_argument('--main-pid', type=int)
    s.add_argument('--session-id', default=os.environ.get('CLAUDE_CODE_SESSION_ID', ''))
    s.add_argument('--native-agents', choices=('selective', 'off'), default='selective')
    s = commands.add_parser('show')
    s.add_argument('--main-pid', type=int)
    s = commands.add_parser('stop')
    s.add_argument('--main-pid', type=int)
    s.add_argument('--pool')
    s = commands.add_parser('move')
    s.add_argument('--from', dest='source', required=True)
    s.add_argument('--to', dest='target', required=True)
    s.add_argument('--count', type=int, default=1)
    s.add_argument('--main-pid', type=int)
    s.add_argument('--pool')
    args = p.parse_args()
    if args.command == 'serve':
        serve(args.pool_dir, args.worker_id, args.once)
    elif args.command == 'list':
        print(json.dumps(owned(), ensure_ascii=False, indent=2))
    elif args.command == 'stop':
        stop(home() / args.pool_id)
    else:
        try:
            raise SystemExit({'start': pool_start, 'show': pool_show, 'stop': pool_stop, 'move': pool_move}[args.pool_command](args))
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            print('llm-worker pool: ' + str(error), file=sys.stderr)
            raise SystemExit(2)
if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError):
        raise SystemExit('worker pool error; inspect owned pool status and preserved logs')
