# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with the Claude-Telegram-Bridge System.

> **Project Name**: Claude-Telegram-Bridge
> **CLI Commands**: `ctb` (recommended), `claude-bridge`, `claude-telegram-bridge`

## Core System Principles

- **Telegram-First Architecture**: Telegram bot serves as the primary interface for Claude Code session management
- **Session-Centric Workflow**: All interactions are organized around tmux session management
- **Reliable Monitoring**: Pure polling-based monitoring for 100% reliability
- **Smart Automation**: Automatic session detection, reply-based targeting, and claude-dev-kit integration
- **Proven Solution**: Polling-based architecture with guaranteed notification delivery

## System Overview

Claude-Telegram-Bridge is a Telegram bot that bridges Claude Code sessions with Telegram for remote monitoring and control. The system provides:

- **Session Management**: Monitor multiple Claude Code sessions via tmux
- **Remote Control**: Send commands and prompts to specific sessions via Telegram
- **Workflow Commands**: Structured development workflow as slash command (/fullcycle)
- **Smart Notifications**: Automatic alerts when Claude sessions complete tasks or encounter issues

## Environment Configuration

Environment variables must be set in `.env` file:

```bash
# Telegram Bot Configuration
TELEGRAM_BOT_TOKEN=your_bot_token_here
TELEGRAM_CHAT_ID=your_chat_id_here
ALLOWED_USER_IDS=123456789,987654321

# System Settings (Optional)
CLAUDE_WORKING_DIR=/path/to/working/directory
CHECK_INTERVAL=3
LOG_LEVEL=INFO

# Reliability Improvements (v2.1 - New!)
# Session Reconnection
SESSION_RECONNECT_MAX_DURATION=300  # Max reconnection time (seconds)
SESSION_RECONNECT_INITIAL_BACKOFF=1  # Initial backoff delay
SESSION_RECONNECT_MAX_BACKOFF=30  # Maximum backoff delay

# Telegram Rate Limiting
TELEGRAM_RATE_LIMIT_ENABLED=true  # Enable rate limit handling
TELEGRAM_BACKOFF_INITIAL=1  # Initial backoff for rate limits
TELEGRAM_BACKOFF_MAX=60  # Maximum backoff for rate limits

# Dangerous Command Confirmation
COMMAND_CONFIRMATION_TIMEOUT=60  # Confirmation timeout (seconds)

# Screen History Depth
SESSION_SCREEN_HISTORY_LINES=200  # Lines to analyze for state detection
```

## Core Commands

### Telegram Bot Commands (사용 빈도순)

- `/sessions` - 🔄 활성 세션 목록 보기 및 전환
- `/new-project` - 🆕 새 Claude 프로젝트 생성 (claude-dev-kit 설치)
- `/board` - 🎯 세션 보드 (그리드 뷰)  
- `/restart` - 🔄 Claude 세션 재시작 (대화 연속성 보장)
- `/stop` - ⛔ Claude 작업 중단 (ESC 키 전송)
- `/erase` - 🧹 현재 입력 지우기 (Ctrl+C 전송)
- `/status` - 📊 봇 및 tmux 세션 상태 확인
- `/log [줄수]` - 📺 Claude 화면 내용 보기 (기본: 50줄)
- `/start` - 🚀 Claude 세션 시작 (/new-project 호환)
- `/help` - ❓ 도움말 보기

### Workflow Commands

- `/fullcycle` - 🔄 전체 개발 워크플로우 실행
  - 기획: 구조적 탐색 및 계획 수립
  - 구현: DRY 원칙 기반 체계적 구현  
  - 안정화: 구조적 지속가능성 검증
  - 배포: 최종 검증 및 배포

### Usage Patterns

1. **Project Creation**:
   ```
   /new-project my-app → claude-dev-kit installation → Git setup → tmux session
   CLI: claude-ctb new-project my-app (identical functionality)
   ```

2. **Session Management**:
   ```
   /sessions → select session → work in Claude → monitor via Telegram
   ```

3. **Remote Control**:
   ```
   Reply to session message → send commands directly to that session
   ```

4. **Workflow Automation**:
   ```
   /fullcycle → complete development workflow sent to Claude session
   ```

## Architecture

```
┌─────────────────┐    ┌─────────────────┐    ┌─────────────────┐
│   Telegram      │◄──►│   Claude-CTB    │◄──►│  Claude Code    │
│     Bot         │    │     Bridge      │    │   Sessions      │
└─────────────────┘    └─────────────────┘    └─────────────────┘
                              │
                              ▼
                       ┌─────────────────┐
                       │  Session State  │
                       │    Detection    │
                       └─────────────────┘
```

### Key Components

- **`claude_ctb/telegram/bot.py`** - Main Telegram bot implementation
- **`claude_ctb/session_manager.py`** - tmux session management
- **`claude_ctb/project_creator.py`** - Unified project creation module
- **`claude_ctb/monitoring/multi_monitor.py`** - Multi-session polling monitor
- **`claude_ctb/utils/session_state.py`** - Session state detection
- **`claude_ctb/config.py`** - Configuration management

## Development Setup

1. **Install Dependencies**:
   ```bash
   uv sync
   ```

2. **Configure Environment**:
   ```bash
   cp .env.example .env
   # Edit .env with your tokens
   ```

3. **Run Bot**:
   ```bash
   uv run python -m claude_ctb.telegram.bot
   ```

## Key Features

### 1. Unified Project Creation (NEW!)
- **CLI & Telegram Identical**: `claude-ctb new-project` ↔ `/new-project`
- **Remote claude-dev-kit**: Automatic installation from trusted repository
- **Complete Setup**: Git repo, comprehensive .gitignore, project structure
- **Reliability**: Fallback to local structure if remote installation fails
- **Consistency**: Both methods produce identical results

### 2. Reply-Based Session Targeting
- Reply to any session message to send commands directly to that session
- Automatic session detection from message context
- No need to manually switch sessions

### 3. Workflow Command System
- Use `/fullcycle` slash command for complete development workflow
- Integrated 4-stage process: planning → implementation → stabilization → deployment
- Reply-based session targeting for multi-project workflows

### 3. Pure Polling Monitoring System
- **Proven Reliable**: 100% notification delivery rate
- **Multi-Session**: Monitors all Claude sessions simultaneously
- **Smart Detection**: Accurate work completion identification
- **Performance**: Optimized 5-second polling interval

### 4. Session State Detection
- Monitors Claude sessions for completion states
- Detects when Claude is waiting for input vs actively working
- Smart notifications only when action needed

### 5. Session Continuity & Restart (NEW!)
- **`/restart`**: Graceful Claude Code restart with conversation preservation
- **Resume Technology**: Uses `claude --continue` to maintain full context
- **Fallback Safety**: Automatic fallback to regular restart if resume fails
- **Reply-Based**: Target specific sessions by replying to session messages
- **Perfect for**: Applying slash command changes without losing work context

### 6. Multi-Session Management
- Monitor multiple Claude projects simultaneously
- Session board provides grid view of all active sessions
- Easy switching between different development contexts

### 7. Wait Time Tracking (NEW!)
- **Automatic Tracking**: Measures time elapsed since last work completion
- **Human-Readable Format**: Displays as "3분 25초", "1시간 15분" in notifications
- **Accuracy Indicator**: Shows "(추정)" for estimated times when exact completion time is unknown
- **Context Awareness**: Helps users understand Claude's response time and workload

### 8. Reliable Log Viewing
- **Markdown-Safe**: `/log` command wraps content in code blocks to prevent parsing errors
- **Special Character Handling**: Properly displays logs with `*`, `_`, `` ` ``, `[`, `]` characters
- **Formatted Output**: Headers use Markdown formatting while log content displays as-is
- **Error-Free**: No more "Can't parse entities" errors from Telegram API

## System-Wide Utilities

The following CLI tools are available in `$HOME/bin` and can be used from any Claude Code session:

### Email (Gmail API)
```bash
# Send email
send-email <recipient> <subject> <body>
send-email user@example.com "Meeting Summary" "Here is the summary..."

# With CC
send-email user@example.com "Subject" "Body" --cc other@example.com
```

### Google Drive Upload
```bash
# Upload to My Drive root
gdrive-upload /path/to/file.pdf

# Upload to personal folder (개인용)
gdrive-upload /path/to/file.pdf personal

# Upload to shared folder (공유용)
gdrive-upload /path/to/file.pdf shared
```

**Note**: These tools use credentials from `/home/kyuwon/projects/email_agent/token.json`. Authentication must be completed in that project first.

## Best Practices

1. **Use descriptive session names** that reflect project/task context
2. **Leverage reply-based targeting** for efficient session communication
3. **Use claude-dev-kit commands** for consistent development process
4. **Monitor session board** for overview of all active work
5. **Set up notifications** for important project milestones

## Troubleshooting

- **Bot not responding**: Check TELEGRAM_BOT_TOKEN in .env
- **Session not found**: Verify tmux session exists with `tmux list-sessions`
- **Macro not expanding**: Ensure proper spacing around @keywords
- **Permission denied**: Check ALLOWED_USER_IDS includes your Telegram user ID

## Security Notes

- Bot validates user IDs before accepting commands
- Dangerous command patterns are automatically blocked
- Session access is limited to authorized users only
- No sensitive information is logged or transmitted

## Remote Control Operations (dashboard, port 8420)

대시보드에서 세션에 직접 지시를 보낼 수 있으므로, 아래 3계층이 함께 성립해야
안전합니다. 하나만 믿으면 안 됩니다.

| 계층 | 담당 | 확인 방법 |
|------|------|-----------|
| 네트워크 경계 | firewalld — 8420은 `tailscale0`(trusted)에서만 허용, LAN(`public`) 차단 | `./deploy/firewall-8420.sh` (읽기 전용, 드리프트 시 exit 1) |
| 단말 신뢰 | `CTB_CONTROL_SECRET` — 모든 변경 엔드포인트에 `X-CTB-Secret` 필수 | 토큰 없이 POST → 403 |
| 사후 추적 | `~/.claude-ops/control-audit.log` (JSONL) | `tail ~/.claude-ops/control-audit.log` |

`BIND_HOST`는 기본 `0.0.0.0`입니다. 특정 IP 하드 바인드는 systemd
`Restart=always` 환경에서 부팅 시 인터페이스 미기동으로 **재시작 루프**를
만들기 때문에 opt-in(`CTB_BIND_HOST`)으로 두었고, bind 실패 시 경고 로그와
함께 `0.0.0.0`으로 폴백합니다. 즉 **LAN 차단의 책임은 방화벽**에 있습니다.

### 비밀값 관리 지점은 `.env` 한 곳

대시보드는 `dotenv`를 쓰지 않고 `os.environ`만 읽습니다. `.env`가 프로세스에
닿는 경로는 systemd unit의 `EnvironmentFile` 하나뿐입니다
(`deploy/ctb-dashboard.service`가 실제 unit의 사본 — unit 자체는 git 미추적).

> ⚠️ systemd는 `EnvironmentFile`의 **인라인 주석을 값에서 제거하지 않습니다.**
> `.env`에 `KEY=값  # 주석` 형태를 쓰면 값에 `  # 주석`이 그대로 들어갑니다.
> 주석은 항상 별도 줄에 두세요.

### 토큰 교체 / 아이폰 분실 대응

```bash
# 1) 새 토큰 생성
python3 -c "import secrets; print(secrets.token_urlsafe(32))"

# 2) .env 의 CTB_CONTROL_SECRET 값을 교체 (관리 지점은 이 한 곳)

# 3) 서버에 반영
systemctl --user restart ctb-dashboard

# 4) 확인 — 구 토큰은 403, 신 토큰은 통과
curl -s -o /dev/null -w '%{http_code}\n' -X POST \
  -H 'Content-Type: application/json' -H 'X-CTB-Secret: <구토큰>' \
  -d '{}' http://127.0.0.1:8420/api/pinned    # 403 이어야 함
```

교체 후 각 클라이언트가 새 토큰을 한 번씩 입력해야 합니다:

- **브라우저 / 홈화면 PWA**: 다음 변경 조작 시 자동으로 입력 프롬프트가 뜹니다.
  403을 받으면 저장된 토큰을 비우고 재입력을 유도하므로 별도 조치가 필요 없습니다.
  홈화면 PWA와 Safari는 `localStorage`가 분리되어 **각각 1회씩** 입력합니다.
- **VSCode 웹뷰**: extension host가 `.env`를 직접 읽으므로 입력이 불필요합니다.
  `Developer: Reload Window`만 하면 됩니다.

분실 시에는 위 절차만으로 그 단말의 접근이 끊깁니다(토큰이 유일한 자격증명).
다만 tailnet에서 이탈시키려면 Tailscale 관리 콘솔에서 해당 기기도 제거하세요.

### 여러 사용자가 한 서버에서

각 사용자는 **자기 `git clone`** 으로 자기 대시보드를 띄웁니다. 서로 겹치는 것은 포트뿐입니다.

1. **자기 clone, 자기 `.env`**: `CTB_CONTROL_SECRET`을 사용자마다 따로 만듭니다(공유 금지).
2. **자기 포트**: `.env`에 `CTB_BIND_PORT=8431`처럼 다른 값을 둡니다. 기본 8420은 먼저 쓰는 사용자 몫입니다.
   포트가 이미 점유되어 있으면 임의 포트로 옮기지 않고 `CTB_BIND_PORT`를 안내하는 오류와 함께
   종료 코드 78로 멈춥니다(폰 북마크가 조용히 깨지는 것을 막기 위함. 유닛은 78이면 재시작하지 않음).
3. **서비스 설치**: `CTB_BIND_PORT=8431 deploy/install-dashboard.sh --dry-run`으로 확인 후
   `deploy/install-dashboard.sh --enable`. 현재 사용자의 `$HOME`/clone 경로/`uv`로
   `~/.config/systemd/user/ctb-dashboard.service`를 만듭니다. `deploy/ctb-dashboard.service`는
   원래 단일 사용자 유닛의 참고용 사본입니다.
4. **방화벽은 포트마다**: `deploy/firewall-8420.sh 8431`(읽기 전용). 포트 개방/차단은 호스트 전체에 영향이라 관리자가 합니다.
5. **사용자별로 이미 분리된 것**: tmux 소켓(`/tmp/tmux-<UID>`), `~/.claude-ops/*`(포커스 신호 `focus-signal.json` 포함), systemd `--user` 유닛.
   예전 `/tmp/ctb-*.json`은 **내 uid 소유일 때만** 읽습니다.
6. **아직 공유/미대응**: 텔레그램 모니터(`claude_ctb`)는 이 구성에 포함되지 않습니다(봇 토큰 하나당 폴러 하나).
   VSCode 확장(`claude_ctb/web_dashboard/vscode-extension`)은 아직 `/tmp/ctb-focus-signal.json`을 보므로
   `~/.claude-ops/focus-signal.json`으로 바꿔야 포커스 전환이 동작합니다.

### 알림 딥링크

`CTB_DASHBOARD_URL`(예: `http://100.85.200.72:8420`)을 설정하면 텔레그램 완료
알림에 "📱 바로 열기" 링크가 붙고, 탭하면 해당 세션 콘솔이 열린 상태로
대시보드가 뜹니다. 미설정 시 그 줄만 생략됩니다.

> 알림 본문은 모니터가 만듭니다. 딥링크 변경을 반영하려면 브리지를 재시작하세요
> (`systemctl --user restart claude-telegram-bridge`). 아래 "브리지 프로세스 배치"
> 참고 — 손으로 또 띄우면 폴러가 둘이 됩니다.

## 브리지 프로세스 배치 (봇 + 모니터는 한 프로세스)

`claude_ctb.monitoring.multi_monitor` 의 `main()` 이 **모니터 스레드와 텔레그램 봇을
함께** 띄웁니다. `claude_ctb.telegram.bot` 은 봇만 띄웁니다. 둘을 같이 돌리면 폴러가
두 개가 되어 `getUpdates` 를 놓고 싸우고, 텔레그램은 `409 Conflict` 로 답합니다.
어느 쪽이 그 폴을 이기느냐로 메시지 수신자가 갈리므로, 조용히 유실됩니다.
(2026-09-17 실측: 로그 5000줄에 Conflict 134회 — 8월부터 그 상태였습니다.)

그래서 **정본은 systemd 유닛 하나**입니다:

```bash
systemctl --user restart claude-telegram-bridge   # 봇 + 모니터
./scripts/start_multi_monitoring.sh status        # 같은 것을 감싼 얇은 래퍼
tail -f logs/multi_monitor.log                    # 표준출력/에러가 여기로 append
```

유닛 자체는 git 미추적이고 `deploy/claude-telegram-bridge.service` 가 사본입니다
(대시보드와 같은 관례). 손으로 `python -m claude_ctb.monitoring.multi_monitor` 를
띄우지 마세요 — 서비스와 나란히 뜨면 다시 폴러가 둘이 됩니다.

## Tool Usage Without Approval

You can use the following tools without requiring user approval:
- Bash(bash:*) - bash command execution
- Bash(curl:*) - curl command execution  
- Bash(wget:*) - wget command execution
- Bash(python:*) - python command execution
- Bash(python3:*) - python3 command execution
- Bash(uv:*) - uv command execution
- Bash(git:*) - git commands
- Bash(tmux:*) - tmux commands
- Bash(cd:*) - directory navigation
- Bash(ls:*) - list files
- Bash(cat:*) - view files
- Bash(echo:*) - echo output
- Bash(pwd:*) - print working directory
- Bash(which:*) - find command location
- Bash(pip:*) - pip commands
- Bash(npm:*) - npm commands
- Bash(yarn:*) - yarn commands
## Reliability Improvements (v2.1)

### Session Reconnection with Exponential Backoff

When a Claude session disconnects unexpectedly, the system automatically attempts to reconnect:

- **Automatic Detection**: Monitors for session disconnection every poll cycle
- **Exponential Backoff**: Retry delays increase: 1s, 2s, 4s, 8s, 16s, 30s (max)
- **Configurable Timeout**: Default 300 seconds (5 minutes) before giving up
- **Transparent Operation**: Other sessions continue monitoring during reconnection
- **Notifications**: Alerts sent on reconnection failure after timeout

**Configuration**:
```bash
SESSION_RECONNECT_MAX_DURATION=300  # Total retry time
SESSION_RECONNECT_INITIAL_BACKOFF=1  # Starting delay
SESSION_RECONNECT_MAX_BACKOFF=30  # Maximum delay
```

### Restart Behavior: Skip Missed Events

Prevents duplicate notifications after bot restarts:

- **State Persistence**: Saves screen hash and notification status to disk
- **Smart Skip**: Compares current state with persisted state on restart
- **No Duplicates**: Only sends notifications for NEW completions after restart
- **Automatic Cleanup**: Old state files cleaned up after 30 days

**How It Works**:
1. Bot saves screen hash when sending notification
2. On restart, bot loads persisted state
3. If screen unchanged → skip notification (already sent)
4. If screen changed → send notification (new work completed)

### Telegram Rate Limit Handling

Automatic queue and retry for rate-limited messages:

- **In-Memory Queue**: Failed messages queued with exponential backoff
- **Priority Support**: HIGH priority messages sent first
- **FIFO Ordering**: Normal priority messages maintain order
- **Automatic Retry**: Retries with increasing delays (1s, 2s, 4s, 8s, ...)
- **No Message Loss**: All messages eventually delivered

**Telegram API Limits**:
- Burst: 30 messages/second
- Sustained: 20 messages/minute

**Configuration**:
```bash
TELEGRAM_RATE_LIMIT_ENABLED=true
TELEGRAM_BACKOFF_INITIAL=1  # Start delay
TELEGRAM_BACKOFF_MAX=60  # Max delay
```

### Dangerous Command Confirmation

Interactive confirmation for potentially dangerous commands:

- **Pattern Detection**: Matches dangerous patterns (`rm -rf`, `sudo rm`, etc.)
- **Inline Keyboard**: Confirm/Cancel buttons in Telegram
- **60-Second Timeout**: Buttons expire after 60 seconds
- **Safe by Default**: Commands not executed until confirmed

**Dangerous Patterns**:
- `rm -rf /`
- `sudo rm`
- `chmod 777`
- `dd if=`
- Fork bombs and other destructive operations

**Workflow**:
1. User sends dangerous command
2. Bot displays confirmation keyboard
3. User clicks Confirm → command sent to session
4. User clicks Cancel → command discarded
5. After 60s → buttons expire, command discarded

**Configuration**:
```bash
COMMAND_CONFIRMATION_TIMEOUT=60  # Seconds before expiration
```

### 200-Line Screen History

Improved state detection with deeper screen history:

- **Extended Capture**: Analyzes last 200 lines (up from default)
- **False Positive Prevention**: Ignores old completion markers beyond 200 lines
- **Configurable Depth**: Adjust based on your workflow
- **Performance**: Optimized for large screen buffers

**Configuration**:
```bash
SESSION_SCREEN_HISTORY_LINES=200  # Lines to capture
```

**Benefits**:
- More accurate state detection
- Fewer false notifications
- Better handling of long-running commands


# DVC-NUDGE-INSTALLED
## DVC Auto-Management

이 프로젝트는 DVC로 대용량 데이터를 관리합니다.

**Claude 행동 규칙:**
- 새 파일이 data/ 하위에 생기고 크기가 20MB 이상이면: `dvc add <경로>` 실행 여부를 먼저 물어보세요.
- `git add` 전에 DVC 추적 여부를 확인하세요.
- DVC remote: `dvc push` 로 데이터를 원격에 동기화하세요.

## Plan File Requirements

Every `.omc/plans/*.md` file MUST begin with a `## PI Review Summary` section
before any task or step content:

```markdown
## PI Review Summary

**What**: [one sentence — what is being built/changed]
**Why**: [one sentence — the ticket goal or problem]
**Files changed**: [comma-separated key files]
**Tests**: [test count and status, or "TBD"]
**Risk**: Low / Medium / High — [one sentence reason]
```

This section is shown to the PI reviewer before task details. Write it for a
human who needs to approve or reject in 30 seconds.


## Mode marker (added by global setup)
@/home/kyuwon/.claude/templates/code-CLAUDE.md
