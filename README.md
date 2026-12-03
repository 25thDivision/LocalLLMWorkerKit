# local-worker
실행 중인 코딩 에이전트 세션이 일을 나누어 내 LLM 서버의 워커에게 맡기게 하는 플러그인입니다. Claude Code, Codex, agy(Antigravity CLI) 세 가지 세션에서 씁니다.
- 세션은 메인이 되어 태스크의 계약(목적, 고칠 수 있는 경로, 검증 명령, 시간 예산)을 쓰고 결과를 판정합니다.
- 구현, 테스트 작성, 조사, 오래 걸리는 실행은 등록한 서버의 모델이 워커로 수행합니다.
- 태스크마다 별도의 Git 작업 폴더(worktree)에서 돌아갑니다. 원본 저장소의 커밋하지 않은 변경은 건드리지 않습니다.
- 성공 여부는 워커의 보고가 아니라 검증 명령의 종료 코드와 바뀐 파일의 검사로 정합니다.
# 필요한 것
- Linux 또는 WSL2. macOS와 WSL이 없는 윈도우에서는 동작하지 않습니다.
- Python 3.9 이상, Git
- 메인으로 쓸 클라이언트 하나와 그 클라이언트에 로그인된 본인 계정. Claude Code는 2.1.257 이상입니다. 메인 세션은 그 계정으로 돌고, 등록한 서버가 맡는 것은 워커입니다.
- Claude Code 프로그램. 워커는 어느 메인을 쓰든 `claude` 를 등록한 서버에 붙여 돌리기 때문에, Codex나 agy를 메인으로 쓰는 기기에도 Claude Code가 설치돼 있어야 합니다. 워커는 Claude 계정을 쓰지 않습니다.
- Anthropic 형식(`/v1/messages`)으로 응답하는 LLM 서버와 그 서버의 모델 이름
# 설치
## Claude Code
세션에서 마켓플레이스를 더하고 플러그인을 설치합니다.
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
## Codex
터미널에서 마켓플레이스를 더하고 플러그인을 설치합니다.
```bash
codex plugin marketplace add 25thDivision/LocalLLMWorkerKit
codex plugin add local-worker@local-llm-worker-kit
```
- 설치한 뒤 Codex 세션에서 `/hooks` 를 열어 이 플러그인의 훅을 검토하고 허용합니다. Codex는 플러그인을 설치해도 훅을 바로 믿지 않습니다.
- Codex가 셸 명령을 샌드박스 안에서 돌리는 설정이면, 그 안에서는 워커 풀의 기록 폴더에 쓸 수 없고 서버에도 닿지 않습니다. 이 플러그인의 명령은 샌드박스 밖에서 돌아야 하고, 그때 Codex가 승인을 물을 수 있습니다.
## agy
터미널에서 저장소 주소로 설치합니다.
```bash
agy plugin install https://github.com/25thDivision/LocalLLMWorkerKit
```
- agy는 기본 설정에서 셸 명령을 돌리기 전에 승인을 묻습니다. 시작 스킬은 점검, 서버 확인, 풀 시작을 각각 명령으로 돌리므로 여러 번 묻습니다.
- agy의 Orchestrator 모델(계획 모델과 실행 모델을 나눠 쓰는 선택지)에서는 확인하지 않았습니다.
# 업데이트
- 시작 스킬은 풀을 띄우기 전에 GitHub에 올라 있는 이 플러그인의 최신 버전을 한 번 읽습니다.
- 새 버전이 있으면 점검 결과의 `UPDATE:` 줄이 그 버전과 업데이트 명령을 알려 줍니다. 풀은 그대로 뜹니다.
- 설치된 버전이 지원하는 최소 버전보다 낮으면 풀을 띄우지 않고 업데이트하라고 알립니다. 심각한 문제를 고친 판이 나왔을 때만 최소 버전을 올립니다.
- GitHub에 닿지 않으면 확인을 건너뛰고 평소처럼 시작합니다. 확인을 끄려면 클라이언트를 띄우기 전에 환경변수 `LLM_WORKER_RELEASE_URL` 을 빈 값으로 둡니다.
업데이트 명령은 터미널에서 칩니다. 끝나면 세션을 다시 엽니다.
```bash
# Claude Code
claude plugin marketplace update local-llm-worker-kit && claude plugin update local-worker@local-llm-worker-kit
# Codex
codex plugin marketplace upgrade local-llm-worker-kit && codex plugin add local-worker@local-llm-worker-kit
# agy
agy plugin install https://github.com/25thDivision/LocalLLMWorkerKit
```
- Claude Code는 `/plugin` 의 Marketplaces 탭에서 이 마켓플레이스의 자동 업데이트를 켜 두면 새 버전을 스스로 받습니다. 기본은 꺼져 있습니다.
# 처음 쓸 때
1. 위의 설치를 마칩니다.
2. 일할 프로젝트 폴더에서 세션을 엽니다. 폴더는 커밋이 하나 이상 있는 Git 저장소여야 합니다. 워커의 작업 폴더가 커밋에서 만들어지기 때문입니다.
3. 시작 스킬을 부릅니다. 등록된 서버가 없으면 점검 결과가 서버를 등록하는 명령을 전체 경로와 함께 알려 줍니다.
4. 아래 "서버 등록"대로 서버를 하나 이상 등록하고 시작 스킬을 다시 부릅니다. 점검 결과와 서버 확인이 지나가면 워커 풀이 뜹니다.
5. 평소처럼 일을 시킵니다. 메인이 일을 태스크로 나눠 워커에게 맡기고 결과를 검증 명령으로 판정합니다.
6. 끝나면 멈춤 스킬을 부르거나 세션을 닫습니다.
# 서버 등록
서버를 하나 이상 등록해야 합니다. 등록은 설정 파일을 쓰기만 하고 서버에 접속하지 않습니다.
```bash
llm-backend add myserver --url http://192.0.2.10:4000 --model my-model
```
- 세션에서 에이전트에게 위 명령을 실행해 달라고 하면 됩니다. `llm-backend` 는 플러그인이 설치된 폴더의 `bin/llm-backend` 입니다. 전체 경로로 부르는 것이 확실하고, 그 경로는 시작 스킬의 점검 결과에 나옵니다.
- 키가 필요한 서버는 키를 환경변수에 담아 두고 변수 이름을 넘깁니다. 키는 명령 줄에 적지 않습니다.
```bash
llm-backend add myserver --url https://llm.example.org --model my-model --auth api_key --key-env MY_LLM_KEY
```
- 한 서버에 모델을 더 등록하려면 `llm-backend model-add myserver other-model` 을 씁니다. `--roles` 로 그 모델이 맡을 역할을 정할 수 있습니다.
- `llm-backend list` 는 등록된 서버와 모델을 보여 줍니다. 키는 보여 주지 않습니다.
- 등록 내용은 `~/.config/local-worker/backends/` 에 서버마다 파일 하나로, 본인만 읽을 수 있는 권한으로 저장됩니다. 세 클라이언트가 같은 등록을 씁니다.
# 쓰는 법
## 스킬 부르기
스킬은 시작, 상태, 멈춤 세 개입니다.
| 클라이언트 | 부르는 법 |
|---|---|
| Claude Code | `/local-worker:start` |
| Codex | `$` 를 치고 고름 |
| agy | `/local-worker:start` |
- Claude Code와 agy에서 상태와 멈춤은 `/local-worker:status`, `/local-worker:stop` 입니다.
- 어느 클라이언트에서든 "local-worker 시작 스킬을 써 줘"처럼 말로 불러도 됩니다.
## 시작
- 점검 결과를 먼저 보여 줍니다. 프로젝트 폴더, 등록된 서버, 이미 떠 있는 풀이 있는지, 주소나 모델을 바꾸는 환경변수가 켜져 있는지를 봅니다.
- 풀이 쓸 서버와 모델마다 짧은 요청을 보내 응답하는지 확인합니다. 실패하면 결과를 보여 주고 그래도 시작할지 묻습니다.
- 워커 풀을 띄우고, 그때부터 세션은 일을 워커에게 맡기는 메인으로 일합니다.
- 에이전트가 일이 크다고 판단하면 시작 스킬을 스스로 불러올 수 있습니다. 그때는 풀을 띄우기 전에 사용자에게 먼저 묻습니다.
## 시작할 때 붙이는 인자
| 인자 | 뜻 |
|---|---|
| `-w N` | 워커 수 |
| `-B a,b` | 쓸 서버 |
| `--native-agents off` | 서브에이전트 끄기 |
| `--no-probe` | 서버 확인 건너뛰기 |
- Claude Code에서는 `/local-worker:start -w 2` 처럼 스킬 이름 뒤에 붙입니다. Codex와 agy에서는 스킬을 부르는 말에 함께 적습니다.
## 상태와 멈춤
- 상태는 풀, 워커, 태스크를 보여 줍니다.
- 멈춤은 돌고 있는 태스크가 있으면 멈추기 전에 한 번 묻습니다.
- 세션을 끝내면 풀도 함께 멈춥니다.
# 동작
## 워커 수와 서버
- 기본 워커 수는 3이고 한 프로젝트가 동시에 돌리는 태스크도 3개입니다. `~/.config/local-worker/env` 에 `export LLM_PROJECT_PARALLEL=5` 처럼 적으면 바뀝니다.
- 서버를 여러 개 등록하면 풀이 워커를 서버에 나눠 둡니다. 나누는 비중은 서버를 등록할 때의 `--max-parallel` 값입니다.
- 서버가 워커보다 많으면 비중이 큰 서버부터 워커 수만큼만 씁니다. 빠지는 서버는 시작할 때 알려 줍니다.
- 풀이 쓸 서버를 고정하려면 `~/.config/local-worker/pool-backends` 에 `서버이름` 또는 `서버이름:비중` 을 적습니다.
## 풀이 떠 있는 동안 막는 것
- 셸로 다른 에이전트 세션(`claude`, `codex`, `agy`)을 띄우는 것
- Claude Code의 Workflow와 TeamCreate
- `--native-agents off` 로 시작했을 때의 서브에이전트
- 이 제한은 풀이 떠 있는 세션에만 적용되고 풀을 멈추면 풀립니다.
## 클라이언트마다 다른 점
| | Claude Code | Codex | agy |
|---|---|---|---|
| 세션을 끝낼 때 | 훅이 멈춤 | 훅이 멈춤 | 워커가 알아채고 멈춤 |
| 대화를 지우면 | 풀이 남음 | 풀이 멈춤 | 풀이 남음 |
- 풀은 세션의 프로세스에 묶여 있습니다. 워커는 그 프로세스가 사라지면 몇 초 안에 스스로 멈춥니다. agy에는 세션이 끝날 때 도는 훅이 없어서 이 방법으로만 멈춥니다.
- Claude Code에서는 대화를 지워도 풀이 남고, 풀을 계속 쓸지 에이전트가 한 번 묻습니다.
- Codex를 닫으면 풀은 바로가 아니라 1분쯤 뒤에 멈춥니다. Codex가 세션 종료 훅을 그때 돌리기 때문입니다.
- Codex에서는 대화를 지우면 풀이 멈춥니다. Codex가 대화를 지울 때와 세션을 닫을 때를 구분해 알려 주지 않기 때문입니다. 시작 스킬을 다시 부르면 됩니다.
- Codex에서 이 플러그인의 명령이 샌드박스 안에서 돌면 점검 결과에 샌드박스 밖에서 다시 돌리라는 오류가 나옵니다.
## Codex는 프로젝트 폴더마다 풀 하나를 같이 씁니다
- Claude Code와 agy는 세션 하나가 프로세스 하나라서 풀이 세션마다 따로입니다.
- Codex는 기기의 모든 세션의 셸 명령을 상주 프로세스 하나가 실행할 수 있습니다. 프로세스만으로는 세션을 가릴 수 없어서, Codex의 풀은 프로젝트 폴더(Git 저장소의 최상위)로 구분합니다.
- 다른 프로젝트의 Codex 세션은 서로의 풀을 보지 못하고 멈추지도 않습니다.
- 같은 프로젝트에 Codex 세션을 둘 열면 둘이 풀 하나를 같이 씁니다. 워커 수와 동시 태스크 수도 그 풀 하나의 것입니다.
- 그 가운데 한 세션을 닫거나 대화를 지우면 풀이 멈추고, 다른 세션이 맡긴 태스크도 취소됩니다.
## 워커가 할 수 있는 것
- 워커는 태스크마다 따로 만들어진 작업 폴더 안에서 파일을 읽고 고칩니다. 원본 저장소, 보호 경로(`tests/`, `config/`, `.claude/` 와 태스크가 정한 경로), 작업 폴더의 `.git` 은 파일 도구로 고치지 못합니다.
- 커밋, 체크아웃, 병합, 푸시처럼 git을 바꾸는 명령은 막혀 있습니다.
- 워커는 Bash, 웹 조회와 검색, 서브에이전트, 그리고 `ssh`, `scp`, `sftp`, `rsync` 를 승인 창 없이 씁니다.
- Bash는 격리 장치가 아닙니다. 워커가 Bash로 실행한 프로그램은 사용자 계정이 할 수 있는 일을 모두 할 수 있습니다. 믿을 수 있는 서버와 기기에서 쓰는 것을 전제로 한 기본값입니다.
- 사용자, 프로젝트, 조직 설정에 적어 둔 Claude Code의 deny와 ask 규칙은 워커에도 그대로 적용됩니다.
- 태스크가 성공으로 판정되려면 허용 경로 밖의 파일이 바뀌지 않아야 하고 검증 명령이 통과해야 합니다. 워커가 무엇을 했든 이 검사는 워커 밖에서 합니다.
## 파일이 놓이는 곳
| 무엇 | 위치 |
|---|---|
| 설정 | `~/.config/local-worker/` |
| 풀과 태스크 기록 | `~/.local/state/local-worker/` |
# 개발
검사는 서버나 계정 없이 돌아갑니다.
```bash
tests/selftest.sh
```
