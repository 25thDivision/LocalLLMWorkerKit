# local-worker
---
실행 중인 Claude Code 세션이 일을 나누어 내 LLM 서버의 워커에게 맡기게 하는 플러그인입니다.
- 세션은 메인이 되어 태스크의 계약(목적, 고칠 수 있는 경로, 검증 명령, 시간 예산)을 쓰고 결과를 판정합니다.
- 구현, 테스트 작성, 조사, 오래 걸리는 실행은 등록한 서버의 모델이 워커로 수행합니다.
- 태스크마다 별도의 Git 작업 폴더(worktree)에서 돌아갑니다. 원본 저장소의 커밋하지 않은 변경은 건드리지 않습니다.
- 성공 여부는 워커의 보고가 아니라 검증 명령의 종료 코드와 바뀐 파일의 검사로 정합니다.
# 필요한 것
---
- Linux 또는 WSL2. macOS와 WSL이 없는 윈도우에서는 동작하지 않습니다.
- Python 3.9 이상, Git
- Claude Code 2.1.257 이상과 로그인된 본인의 Claude 계정. 메인 세션은 이 계정으로 돌고, 등록한 서버가 맡는 것은 워커입니다.
- Anthropic 형식(`/v1/messages`)으로 응답하는 LLM 서버와 그 서버의 모델 이름
# 설치
---
Claude Code 세션에서 마켓플레이스를 더하고 플러그인을 설치합니다.
```
/plugin marketplace add 25thDivision/LocalLLMWorkerKit
/plugin install local-worker@local-llm-worker-kit
/reload-plugins
```
설치하지 않고 한 세션에서만 써 보려면 저장소를 받아 둔 뒤 이렇게 띄웁니다.
```bash
git clone https://github.com/25thDivision/LocalLLMWorkerKit.git
claude --plugin-dir LocalLLMWorkerKit/plugins/local-worker
```
# 처음 쓸 때
---
1. 위의 설치 세 줄을 칩니다.
2. 아래 "서버 등록"대로 서버를 하나 이상 등록합니다.
3. Claude에게 `llm-backend list` 를 실행해 달라고 해서 등록된 서버와 모델이 보이는지 확인합니다.
4. 일할 프로젝트 폴더에서 Claude Code를 엽니다. 폴더는 커밋이 하나 이상 있는 Git 저장소여야 합니다. 워커의 작업 폴더가 커밋에서 만들어지기 때문입니다.
5. `/local-worker:start` 를 칩니다. 점검 결과와 서버 확인이 지나가면 워커 풀이 뜹니다.
6. 평소처럼 일을 시킵니다. 메인이 일을 태스크로 나눠 워커에게 맡기고 결과를 검증 명령으로 판정합니다.
7. 끝나면 `/local-worker:stop` 을 치거나 세션을 닫습니다.
# 서버 등록
---
서버를 하나 이상 등록해야 합니다. 등록은 설정 파일을 쓰기만 하고 서버에 접속하지 않습니다.
```bash
llm-backend add myserver --url http://192.0.2.10:4000 --model my-model
```
- 플러그인이 켜져 있는 동안 `llm-backend` 는 Claude가 쓰는 셸에서 바로 불립니다. 세션에서 Claude에게 위 명령을 실행해 달라고 하면 됩니다.
- 키가 필요한 서버는 키를 환경변수에 담아 두고 변수 이름을 넘깁니다. 키는 명령 줄에 적지 않습니다.
```bash
llm-backend add myserver --url https://llm.example.org --model my-model --auth api_key --key-env MY_LLM_KEY
```
- 한 서버에 모델을 더 등록하려면 `llm-backend model-add myserver other-model` 을 씁니다. `--roles` 로 그 모델이 맡을 역할을 정할 수 있습니다.
- `llm-backend list` 는 등록된 서버와 모델을 보여 줍니다. 키는 보여 주지 않습니다.
- 등록 내용은 `~/.config/local-worker/backends/` 에 서버마다 파일 하나로, 본인만 읽을 수 있는 권한으로 저장됩니다.
# 쓰는 법
---
## 시작
---
```
/local-worker:start
```
- 점검 결과를 먼저 보여 줍니다. 프로젝트 폴더, 등록된 서버, 이미 떠 있는 풀이 있는지, 주소나 모델을 바꾸는 환경변수가 켜져 있는지를 봅니다.
- 풀이 쓸 서버와 모델마다 짧은 요청을 보내 응답하는지 확인합니다. 실패하면 결과를 보여 주고 그래도 시작할지 묻습니다.
- 워커 풀을 띄우고, 그때부터 세션은 일을 워커에게 맡기는 메인으로 일합니다.
- Claude가 일이 크다고 판단하면 이 스킬을 스스로 불러올 수 있습니다. 그때는 풀을 띄우기 전에 사용자에게 먼저 묻습니다.
## 시작할 때 붙이는 인자
---
| 인자 | 뜻 |
|---|---|
| `-w N` | 워커 수 |
| `-B a,b` | 쓸 서버 |
| `--native-agents off` | 서브에이전트 끄기 |
| `--no-probe` | 서버 확인 건너뛰기 |
## 상태와 멈춤
---
```
/local-worker:status
/local-worker:stop
```
- 상태는 풀, 워커, 태스크를 보여 줍니다.
- 멈춤은 돌고 있는 태스크가 있으면 멈추기 전에 한 번 묻습니다.
- 세션을 끝내면 풀도 함께 멈춥니다. `/clear` 로 대화를 지운 뒤에는 풀을 계속 쓸지 Claude가 한 번 묻습니다.
# 동작
---
## 워커 수와 서버
---
- 기본 워커 수는 3이고 한 프로젝트가 동시에 돌리는 태스크도 3개입니다. `~/.config/local-worker/env` 에 `export LLM_PROJECT_PARALLEL=5` 처럼 적으면 바뀝니다.
- 서버를 여러 개 등록하면 풀이 워커를 서버에 나눠 둡니다. 나누는 비중은 서버를 등록할 때의 `--max-parallel` 값입니다.
- 서버가 워커보다 많으면 비중이 큰 서버부터 워커 수만큼만 씁니다. 빠지는 서버는 시작할 때 알려 줍니다.
- 풀이 쓸 서버를 고정하려면 `~/.config/local-worker/pool-backends` 에 `서버이름` 또는 `서버이름:비중` 을 적습니다.
## 풀이 떠 있는 동안 막는 것
---
- Bash로 다른 `claude` 를 띄우는 것
- Workflow와 TeamCreate
- `--native-agents off` 로 시작했을 때의 서브에이전트
- 이 제한은 풀이 떠 있는 세션에만 적용되고 풀을 멈추면 풀립니다.
## 워커가 할 수 있는 것
---
- 워커는 태스크마다 따로 만들어진 작업 폴더 안에서 파일을 읽고 고칩니다. 원본 저장소, 보호 경로(`tests/`, `config/`, `.claude/` 와 태스크가 정한 경로), 작업 폴더의 `.git` 은 파일 도구로 고치지 못합니다.
- 커밋, 체크아웃, 병합, 푸시처럼 git을 바꾸는 명령은 막혀 있습니다.
- 워커는 Bash, 웹 조회와 검색, 서브에이전트, 그리고 `ssh`, `scp`, `sftp`, `rsync` 를 승인 창 없이 씁니다.
- Bash는 격리 장치가 아닙니다. 워커가 Bash로 실행한 프로그램은 사용자 계정이 할 수 있는 일을 모두 할 수 있습니다. 믿을 수 있는 서버와 기기에서 쓰는 것을 전제로 한 기본값입니다.
- 사용자, 프로젝트, 조직 설정에 적어 둔 deny와 ask 규칙은 워커에도 그대로 적용됩니다.
- 태스크가 성공으로 판정되려면 허용 경로 밖의 파일이 바뀌지 않아야 하고 검증 명령이 통과해야 합니다. 워커가 무엇을 했든 이 검사는 워커 밖에서 합니다.
## 파일이 놓이는 곳
---
| 무엇 | 위치 |
|---|---|
| 설정 | `~/.config/local-worker/` |
| 풀과 태스크 기록 | `~/.local/state/local-worker/` |
# 개발
---
검사는 서버나 Claude 계정 없이 돌아갑니다.
```bash
tests/selftest.sh
```
