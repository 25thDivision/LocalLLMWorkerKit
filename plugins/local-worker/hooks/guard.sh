#!/usr/bin/env bash
# local-worker plugin hooks: a cheap shell gate, then guard.py for the decisions.
# Claude Code and Codex run this as "${CLAUDE_PLUGIN_ROOT}/hooks/guard.sh" <event>,
# agy runs it as ./hooks/guard.sh <event> from the plugin folder. Both give a JSON
# object on stdin and read stdout; printing nothing and exiting 0 means "no opinion,
# carry on". This script always exits 0.

# Worker sessions and mains started by the older launcher enforce their own rules.
if [[ ${LLM_TASK_MANAGED:-} == 1 || ${LLM_MAIN_MANAGED_DELEGATION:-} == 1 ]]; then
    exit 0
fi

event=${1:-}

# Resolved only when Python is needed: the cheap path below starts no other program.
locate() {
    here=$(readlink -f "$0" 2>/dev/null)
    here=${here%/*}
    [[ -n $here && -f $here/guard.py ]] || exit 0
}

case $event in
    pretooluse)
        # Decide in the shell whether this session can have a live pool at all, so
        # sessions without one never pay for starting Python.
        pools=${LLM_POOL_HOME:-${XDG_STATE_HOME:-$HOME/.local/state}/local-worker/pools}
        if [[ ! -d $pools ]]; then
            exit 0
        fi
        pid=$PPID
        found=
        steps=0
        while (( pid > 0 && steps < 40 )); do
            steps=$((steps + 1))
            stat=
            { IFS= read -r stat < "/proc/$pid/stat"; } 2>/dev/null
            if [[ -z $stat ]]; then
                break
            fi
            comm=${stat#*(}
            comm=${comm%%)*}
            rest=${stat##*)}
            # After the closing parenthesis: " STATE PPID ..."
            rest=${rest# }
            rest=${rest#* }
            ppid=${rest%% *}
            if [[ $comm == claude || $comm == codex || $comm == agy ]]; then
                found=$pid
                break
            fi
            word=
            IFS= read -r -d '' word 2>/dev/null < "/proc/$pid/cmdline"
            base=${word##*/}
            if [[ $base == claude || $base == codex || $base == agy ]]; then
                found=$pid
                break
            fi
            if [[ -z $ppid || $ppid == "$pid" ]]; then
                break
            fi
            pid=$ppid
        done
        if [[ -z $found ]]; then
            exit 0
        fi
        live=
        for file in "$pools"/p-*/pool.json; do
            [[ -f $file ]] || continue
            [[ -e ${file%/pool.json}/STOP ]] && continue
            text=
            { IFS= read -r -d '' text < "$file"; } 2>/dev/null
            # json.dump(..., indent=2) writes the main process as "pid": PID,
            if [[ $text == *"\"pid\": $found,"* ]]; then
                live=1
                break
            fi
        done
        if [[ -z $live ]]; then
            exit 0
        fi
        locate
        if command -v python3 >/dev/null 2>&1; then
            exec python3 -B "$here/guard.py" pretooluse
        fi
        exit 0
        ;;
    session-start|session-end)
        locate
        if command -v python3 >/dev/null 2>&1; then
            python3 -B "$here/guard.py" "$event" || true
        fi
        exit 0
        ;;
    *)
        exit 0
        ;;
esac
