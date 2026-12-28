# ctb-dashboard

Monitor and control Codex and Claude Code sessions in a browser. Standalone PyPI package extracted from [Claude-Telegram-Bridge](https://github.com/kyuwon-shim-ARL/claude-ops).

## Requirements

- Python 3.10+
- `tmux` and the CLI for each agent you want to run

## Installation

```bash
pip install ctb-dashboard
```

From source:

```bash
git clone https://github.com/kyuwon-shim-ARL/claude-ops
cd claude-ops/ctb-dashboard
pip install -e .
```

Or straight from a git subdirectory without cloning:

```bash
pip install "git+https://github.com/kyuwon-shim-ARL/claude-ops#subdirectory=ctb-dashboard"
# or with uv
uv pip install "git+https://github.com/kyuwon-shim-ARL/claude-ops#subdirectory=ctb-dashboard"
```

## Usage

```bash
# Start the dashboard server (default: http://0.0.0.0:8420)
ctb-dashboard
```

Open `http://<host>:8420` in your browser. The dashboard discovers Codex and Claude Code tmux sessions and streams their state via SSE.

On phones and desktops, the default address opens a session directly.
A session link takes priority, followed by an open question in the same tab,
the first live session in the queue, the last session on this device, and
finally the first available session. Close the console with **×** or open
`/?board=1` to see the cards. If there are no sessions, use **+ 새 세션**.

### Switch agents within a project

The session rail, work queue and console title use a **blue terminal** for
Codex, an **orange starburst** for Claude and a **green `$_`** for Bash.
Hover over a symbol or focus the title symbol to see its name.
**Ctrl+F** opens session search with the same symbols and screen reader labels.
Start with `codex:`, `claude:` or `bash:` to filter by session type.

Bash sessions accept one line at a time, including at SSH prompts reached
through a Python 3 wrapper such as `python3.12`. Check the current prompt
before sending. The dashboard blocks shell input when it detects a local
Claude or Codex process in the pane.

Select the other symbol in the header to switch. On narrow screens tap
**⋯** first. A **+** starts the other agent in this checkout.
An existing agent keeps its session, including any work in progress. Both
agents can edit the same files. Use separate worktrees for independent edits.

Press **Ctrl+Shift+Tab** to switch between Codex and Claude in the same
checkout. If the browser switches tabs, use **Alt+Shift+Backslash**
(**Option+Shift+Backslash** on macOS). Korean keyboards may label this key
**₩**. Both shortcuts start a missing counterpart just like the header button.
Holding the key down triggers a single switch.

| Action | Shortcut |
| --- | --- |
| Jump to a numbered session | Hold Ctrl for hints, then press 1–9 |
| Previous or next session | Ctrl+[ or Ctrl+] |
| Switch between the full terminal (**전체 보기**) and results (**결과만**) | Ctrl+Shift+, |
| Previous or next entry in **결과만**, including running, stopped and incomplete requests | Ctrl+Shift+[ or Ctrl+Shift+] |
| First idle session in the current order | Ctrl+Backslash |
| Switch Codex ↔ Claude | Ctrl+Shift+Tab or Alt+Shift+Backslash |
| Search sessions | Ctrl+F |
| Return to the last session in the installed app or VSCode | Ctrl+Tab |
| Toggle the work queue | Ctrl+Backquote (Option+Backquote on macOS) |
| Move the current session to the front, adding it if needed | Alt+Shift+↑ |
| Move the queued session one position earlier or later | Alt+Shift+← or Alt+Shift+→ |
| Open or close the figure and table panel (**그림·표**) | Ctrl+. |
| Open or close the request list (**요청 목록**) | Ctrl+Shift+. |
| Open or close questions waiting for your answer (**답할 질문**) | Ctrl+Shift+/ |
| Toggle a question about the selected result | Ctrl+/ |
| Search saved follow-up questions and answers (**문답 찾기**) | Alt+/ (Option+/ on macOS) |
| Arm or cancel sending one key to the terminal | Ctrl+, |
| Show or hide the right panel | Ctrl+Shift+Backquote |
| Show shortcut help | ? |

Use Cmd for session navigation on macOS. Answer navigation, Ctrl+Shift+Tab
and the Ctrl shortcuts with comma, period or slash use Control on both platforms.
The queue shortcuts use Option on macOS and leave the selected
session in view. If the browser handles a navigation shortcut itself, use Alt
(Option on macOS) instead, for example **Alt+3** or **Alt+Shift+Backslash**.
These shortcuts work from the result reader, the input and the side panel,
including interactive previews. Session search, output search and modal
dialogs keep control of the keyboard until dismissed.

**×** closes the console and keeps the session running. The red trash
button ends the current session. If the safety check blocks it, review the
reason and press the trash button again within three seconds to force it.
Changing sessions disarms the button. Ending a worktree can move its
directory and branch to the project's trash for seven days. **Alt+Shift+Q**
restores the last closed session. **Ctrl+Q** and **Alt+Q** retain the keyboard
behavior of retrying a blocked plain session immediately. Some browsers
reserve Ctrl+Q for quitting the browser.

Each agent retains its own conversation and draft. Immediately after switching,
**Claude 답변 → 초안** or **Codex 답변 → 초안** appends the other agent's last
answer to the draft for review. You decide when to send it. The new-session
dialog remembers the last successful agent choice on this device. In session
search, try `codex:alpha` or `claude:alpha`.

Pairing and the figure library use the active tmux directory and the session
name together. Supported names are `codex_<project>` and `claude_<project>`,
optionally followed by `_wt_<worktree>` for a checkout under
`<project>/.claude/worktrees/`. Projects must be under `CTB_PROJECTS_ROOT`.
Both features exclude bash-only sessions.

### Change the model and check usage

Click the model name next to **Codex** or **Claude** in the console header.
On narrow screens open **⋯** first. Select a model and, on Codex, a supported
reasoning effort. Press **이 세션에 적용** while the agent is idle and the
terminal input is empty. The server checks the current pane and process again
before sending input. A session change or an unexpected screen stops the action.

- Codex models and effort levels come from the CLI's local `models_cache.json`.
  Claude uses the model picker's **s** shortcut for this session only. If
  Claude warns that the conversation must be read again, choose **변경 확인**
  or **취소**. The dashboard never selects the option to save a new default.
  Support depends on the installed CLI and the models available to your account.
- **모델과 사용량** shows the recorded token totals for this conversation
  and the last reported remaining quota and reset times. Cache and reasoning
  are included in the totals. An incomplete Claude transcript is labelled
  **읽은 구간 사용량**. **결과만** shows a separate expandable usage summary
  for each answer with recorded usage.
- The model button in the header shows the remaining percentage and time
  until each reset. It updates with the session and switches from days and
  hours to hours and minutes below one day. When Codex shows only a
  percentage, the dashboard can fill in the reset time from another local
  session on the same login. It checks the five-hour and weekly limits
  separately. Percentages and token counts stay with each session.
  **갱신 시각 미확인** means no valid reset time is available for that login
  and window.
- In Codex, type `/usage` and choose **사용 내역 열기** in **답할 질문**.
  The panel shows the CLI's account heading and current report. Change tabs,
  refresh or close it there. Narrow terminals offer **다음 보고서**.
  Redeeming a reset still requires **전체 보기**.
- Usage comes from the local Codex rollout, the live Codex footer or the
  Claude transcript and matching HUD sample. Check the sample time. A menu
  can retain the same pane's last footer reading for up to five minutes.
  The dashboard makes no billing API calls.
- **로컬 계정** identifies the installed login or switcher's selection.
  A running session can still hold an earlier login. The dashboard clears
  pre-switch quota and flags processes started before a switch. A direct
  Codex login also invalidates older samples. When available, the local
  `~/bin/cxa whoami` helper supplies the updated slot name. Check the
  session account in the usage report. Conversation totals and historical
  answer readings stay with their original conversation.

### Check Codex restarts after an account switch

After `!cxa next`, click **Codex · 재시작 필요** or **재시작 대기** on the board
to see the affected sessions. You can also type `cxa:` in session search and
add part of a project name. **재시작 대기** means the restart helper is waiting
on that process. **재시작 필요** means the process predates the switch and
no matching helper is running. Opening the list never restarts a session.

Inside Codex, run `!cxa status` for your current pane and outstanding cases,
or `!cxa status --all` for every running foreground Codex TUI in this tmux
server and Codex home. The report also flags panes in the current switch log
that are still open without a visible Codex process, including intentional
exits. Omit `!` in a shell. **같은 대화 재개** requires both
a new process and a conversation lock matching the restart log. **전환 후 시작**
only establishes process age. Neither check confirms the account in memory.
Timeout details refer to the final recorded wait sample.

For a timed-out pane, finish its pending input or work, check the pane ID again,
then use `!cxa restart %123` with that ID. If several conversations are open,
choose the one to resume manually. The dashboard and CLI need Linux procfs
and the local `cxa` switch marker in `$CODEX_HOME/accounts/.switched`.

### Find a request and read its answer

Every Codex and Claude console starts in **결과만** when a control token
and request history are available. It shows the latest completed answer
with its request and follows new answers as they arrive. Use the arrows or
**Ctrl+Shift+[** and **Ctrl+Shift+]** to move through the history in order.
The counter includes running, stopped and incomplete requests. A request
shows the original text and its status. A running request shows live progress, then
its answer in the same place when it arrives. **요청 보기** jumps straight to it.
Stopped or incomplete requests show the last public progress update if available.
At either end, while the history is loading and in **전체 보기**, the shortcuts
do nothing and never change the session. **최신** resumes
following new answers.

Claude can send another final answer when background work finishes. The reader
shows it as **Claude 후속 답변**, with its own history entry and copy button.
The first answer stays available. Internal task notifications stay hidden.
These replies have separate numbers and do not change the percentage of
user requests answered. A change in the Claude terminal prompts the reader
to check the transcript sooner.

Send a prompt from the reader to see its text immediately. **전송 중** means
the dashboard is sending it. **전송됨 · 접수 확인 중** means the terminal
accepted the input. **접수됨** appears once the same text has a new request ID
in the session history. A queue notice, a prompt left in the terminal input
and an unconfirmed send each have their own status. Use **전체 보기** to
check an uncertain delivery before sending again. The reader also recognizes
human instructions Claude records in its queue. If another answer arrives
first, it stays visible alongside the unconfirmed receipt.

Sending a local `!` command keeps your place in the reader. Use **실행 결과**
above the message box to open the live terminal and **보던 답변** to return.
Local commands and their output stay out of the request list, answer copies
and follow-up context.

While the request runs, the reader shows the latest public update. Recorded
plans show their current step and completed count. Updates stay separate
from the final answer and the material sent with a follow-up. Reading an
older answer or writing a question keeps that result in place. A compact
notice lets you jump to the running request or the newer answer.

Choose **전체 보기** just above the message box to see the live terminal and
**결과만** to return. **Ctrl+Shift+,** switches between these views and
keeps your draft in place. Each session remembers its own toggle while the page
is open. Reloading restores the default. Shells and sessions without a
readable history open in the terminal. The reader shows the full request
above the answer. In the terminal, **내 요청** expands the matching prompt
above the same toolbar. The list and question buttons stay near the input.

When a long question has a final answer, use **답변으로 ↓** beside the first
request to jump to the reply. **질문으로 ↑** returns to the entire question,
including additional instructions. The reader checks the displayed height
again when the pane or font size changes. Short questions, pending requests
and interrupted turns have no jump buttons. Neither button changes the
selected turn or the message draft.

Use **그림·표**, **요청 목록**, **답할 질문** and **이 결과에 질문**
beside one another above the prompt. The **자료** button in the console
header also opens the panel. In **요청 목록**, search the request text, reverse the order, or filter by
status. Selecting a row keeps that result in view as new replies arrive.
On a phone the list closes when you open a result.

Use **Shift+click** to select a range from the last clicked request, or
**Ctrl+click** (also Cmd+click on macOS) to add or remove individual rows.
**Ctrl+Shift+click** adds a range. The checkboxes also work on touchscreens.
Choose **요청·답변 복사** or press **Ctrl+C** while focused on the rows.
The copied Markdown follows conversation order, includes follow-up prompts
grouped with their answer, and marks unfinished requests. Filtering removes
hidden rows from the selection. **Esc** clears the selection in the panel.

The header copy button and **답변 복사** copy the result you are reading,
including earlier results, with Markdown text and rich HTML where supported.
They are disabled while a result is loading or pending. In **전체 보기** the
header copies the latest answer. Select text to copy just part of the output.

- Press **Ctrl+Shift+Backquote** to show or hide the right panel. Use
  **Alt+Shift+Backquote** (Option on macOS) if the host takes that shortcut.
  **Ctrl+Backquote** still toggles **처리 순서**. On desktop the main
  message box keeps focus and your draft when you toggle the panel.
- A link such as `/?session=codex_project&turn=<turn-id>` opens the matching
  answer if it is still in that conversation. The URL is cleared on entry.
  A missing or expired ID falls back to the usual latest result.
- Follow-up instructions during one turn are grouped with its single answer.
  Counts include each instruction. The percentage measures requests with a
  final answer. A running task can also show completed steps when the agent
  recorded a plan.
- History belongs to the active conversation in this tab. The server
  matches the exact tmux pane and CLI process to a Claude hook or live
  session registration, or to a primary Codex rollout. If the match is
  ambiguous the reader stays empty. Tool output, intermediate commentary
  and subagent conversations are excluded.
- The reader polls while the console is visible. Its in-memory index starts
  with up to 96 MiB from the end of the transcript and retains up to 120
  requests and up to 120 separate Claude follow-up answers. They share
  a target of 400,000 characters. Individual records over
  2 MiB are skipped. The panel indicates when history is limited.

### Ask about a result

Choose **이 결과에 질문** above the message box or at the bottom of either
right-panel tab to open a separate conversation. The number beside the
button identifies the source request. **Ctrl+/** opens the conversation
and returns to the previous view on a second press.
Select text in the answer first to quote it. For a request without a final
answer, choose **이 요청에 질문**. You can change the target at the top of
the conversation. Expand **보낼 자료** above the editor to inspect the
recipient, each source, omissions and limits. Above the question field,
**메인 연동** starts on. It follows the main session's provider, model and
reasoning effort for both request and result questions. The composer shows
the effective settings. Press **질문 보내기** or Enter. Shift+Enter inserts a newline.

Choose the blue terminal for **Codex** or the orange starburst for **Claude**,
or pick a model or effort to override the main session. The browser remembers
the last choice for other results in the same conversation and keeps separate
settings for each provider. Drafts retain their recipient in the original tab.
Click **메인 연동** to resume following the main session. Switching it off
keeps the current settings fixed. These choices never change the main CLI.

**기본 모델** offers the effort levels shared by the listed models. Pick a
specific model for its full list. **기본 강도** leaves the effort to the CLI.
If the session model cannot be identified or the requested setting is
unavailable in the question runner, the corresponding selector shows the
CLI default. Replies and exports show the requested effort when available.

Each question requests one reply. The dashboard waits up to ten minutes
for `max`, `ultra` and `persistent`, and two minutes otherwise. The sidebar
keeps tools and delegation disabled even in these modes.

The back arrow names the tab you will return to. It and the browser's
Back button restore the previous file or request list, including filters,
the selected revision and scroll position. **접기** closes the desktop
panel. On a phone use the close button to return to the main session.

Switching sessions keeps each open question on its original request. When
you return, the dashboard restores the draft, selection, scroll position
and active editor. Closing a question explicitly keeps it closed. Reloading
the same tab resumes an open question before the usual queue landing. A link
such as `/?session=codex_project&turn=<turn-id>&view=questions` opens that
answer and its conversation if the result is still in the live transcript.
Typing a question counts as work and pauses the idle timer, as does dictation.
Sending a question resets the timer. It stays paused while the visible
conversation is waiting for its answer.

Each send uses a separate CLI call with the selected provider's login and
consumes its quota. Asking a question leaves the main session untouched.
The question runner uses an empty working directory, disables
tools and runs without resuming a conversation. Use recent CLIs that
support Codex ephemeral execution and Claude safe mode. The Codex call
uses a temporary configuration directory with links to its file login
and locks. The local model catalogue supplies the available Codex IDs.

### Choose evidence for one result

The verification build implements scope A. It reads the selected request,
its final answer and saved follow-ups on this exact version. It cannot
establish uninterrupted workspace history across main requests. It makes
no background AI calls and does not attach project files or wiki pages.

- **문답 포함** starts with the last three ordinary exchanges. A turn that
  relied on an earlier quote stays out until you opt in to include its quote.
  **인용까지 더 잇기** includes those quotes and then older complete exchanges,
  newest first, within a shared budget of 12,000 extra Unicode code points.
- **근거 붙이기** searches just this result when opened or when you run a
  search. Type a keyword or open a saved answer and use **이번 질문에 붙이기**.
  Select a span of the answer if needed. The question and its entire quote
  accompany it. Direct selections take priority over automatic history.
  **인용 직접 입력** accepts an excerpt of up to 2,000 characters as user input.
- Clearing **문답 포함** also removes direct attachments and the extension
  choice. A provider or result-version change clears prior sharing choices.
  Recovered exchanges, pre-upgrade replies with unknown provenance, replies
  from another provider, and answers derived from direct attachments require
  explicit selection and confirmation. Every direct attachment expires on
  success. An earlier version, an unsaved reply or an archived item is read-only.
- The main request and answer retain their beginning and end above 6,000
  and 18,000 characters. Each recent answer retains up to 6,000. The new
  question accepts 3,000. These limits cover up to 68,000 source characters
  including the question, excluding framing and identifiers. Token counts vary.
- Click **[S1]** in a reply to see what the provider received and highlight it
  in the original. **보낸 자료** lists everything sent, including uncited items.
  The reference verifies a passage, without rating the model's interpretation.
  Stale or unknown sources are unavailable. Escape closes the inspector.
- Preview and send use the same server-side selection. A changed source,
  version, recipient or archive generation stops the send. Each submission
  has a unique number. **전송 상태 확인** checks a lost response without
  retrying it. Closing the tab does not cancel provider processing or charges.
  A late reply after an archive operation is kept with archived exchanges.
- To suspend history use per provider, set **CTB_QUESTION_CONTEXT_DISABLED**
  in the service environment and restart the dashboard. Code and schema can
  stay in place. Browsing, exporting and current-result questions remain
  available. Keep a private SQLite backup before deploying an upgrade.

### Find a previous follow-up

Press **Alt+/** or choose **문답 찾기** in the right panel. Recent exchanges
appear first across sessions. Select **현재 세션** to narrow the list or
**보관함** to browse archived replies without restoring them. Search words
can match the question, answer, quote, original request, request number,
session, model or effort. The search uses the same live transcript check
as the conversation. It omits requests outside the reader's history window
and requests that no longer belong to a connected session.

On desktop use the arrow keys to preview replies. On a phone tap a result
and use **목록** to return. **원래 대화 열기** goes to that question in its
original session. Previewing alone keeps the current session and draft in
place. In **요청 목록**, click **문답 N개** to go straight to a conversation.
If a request search turns up empty, **이 검색어로 문답 찾기** reuses the query.

### Keep, recover and transfer questions

- **이전 문답 더 보기** loads earlier replies in groups of 20. **내보내기**
  downloads all unarchived pairs for this result as UTF-8 text, including
  earlier pages. **보관** starts a fresh conversation without erasing replies.
  **복원** brings archived replies back alongside newer ones. After a restore,
  check **문답 포함** explicitly to send earlier context to an AI.
- Unsent drafts and the open location use this tab's `sessionStorage`.
  Drafts clear after a successful reply or a rejected control token. Closing
  the tab can discard a draft. Reloading never resubmits a question. If the
  server reports a storage problem, export the reply before leaving the page.
- The server saves completed exchanges under the exact session name and
  request ID in `$CTB_STATE_DIR/questions/history.sqlite3` (by default
  `~/.claude-ops/questions/history.sqlite3`). The directory is private
  (0700) and the database uses mode 0600. It contains plaintext questions,
  quotes, answers, provider, model, requested effort and version metadata.
  It also stores restrictions, archive generations, submission status,
  source spans and hashes. It does not store a second copy of the model input.
  Protect backups
  accordingly. Access requires the control token and a matching live request.
  A reused session name cannot attach another transcript's history. Rows
  survive the reader's rolling window. Export while the request is still
  accessible or use SQLite's backup API for the complete database.
- The audit log records the session and outcome without the question or
  answer. The old page-only implementation left no server transcript to
  migrate. Keep any old tab open and copy visible text before upgrading.
  The local `question_store.recover` function accepts verified original
  pairs for an exact session, request and version. An identical import is
  idempotent. Imported rows carry a recovery label and no invented date.
- **작업에 전달** opens a preview. Choose this or another running AI session,
  select the last pair, recent three or entire conversation, edit the quote,
  and enter a task. **전달하고 이동** submits those fields once and opens the
  recipient session for its reply. The recipient may use its own tools and
  quota. Unsent drafts and the original result stay out of the transfer.
  A stale target, a shell, a pending approval or a populated terminal
  composer blocks the transfer. Return to the source session to keep asking
  about the original result.

### Listen to a result

In **결과만**, the speaker reads the selected answer using browser speech
synthesis. The previous and next buttons skip by sentence. Press the
speaker again to pause and resume from the current sentence. Choose
**한 문장씩** to stop after each sentence. The speed button opens playback
speed and Korean voice settings. Device voices take priority. Voices marked
**온라인** can send text to their speech provider. If the browser exposes no
Korean voices, it supplies its default voice. Switching results or sessions
ends playback. In **전체 보기**, the speaker still requests a session briefing.

- **쉽게 듣기** lets you choose Codex or Claude before sending the request
  and answer for a plain-language explanation in Korean. Confirm to spend
  that provider's quota. The same context limits apply as for follow-up
  questions. Check numbers against the original with **원문 듣기**.
- **이 문장에 질문** pauses the narration and quotes the current sentence.
  Type a question or use the question microphone to draft one. With
  transcription enabled, the recording goes to OpenAI without terminal
  hints. Review the draft and send it yourself. Choose **답변 듣기** to
  hear a follow-up. If you started with the panel closed, the back arrow
  marked **낭독** or the browser's Back button returns you directly to the
  paused sentence. Press **다음 문장** to continue.
- Speech controls depend on browser support. Dictation requires a secure
  context, microphone permission and a configured transcription service.

### Answer the agent's questions

When a new live choice is ready, the desktop result reader opens **답할 질문**
and focuses the first option if your draft is empty. It respects a folded
panel or an active follow-up. A phone shows a shortcut above the message box.
No choice is selected by focusing it.

Click **답할 질문** above the prompt or at the bottom of either library tab.
The panel preserves line breaks and indentation. Use **코드 복사** on a
fenced code block to copy just its contents, including the line breaks.
Long lines scroll horizontally inside the block.

An active Codex command approval appears separately at the top of **답할 질문**.
Review the command and choose **이번만 승인** or **거절**. The dashboard checks
the same session and prompt again, then sends the one-time shortcut or Escape.
It never saves a permission rule. **전체 보기** opens the terminal without
pressing a key. Use it if Codex has omitted part of the command or the panel
cannot verify the dialog. You can keep drafting ordinary answers while approval
is pending. Their send button becomes available again when the dialog closes.
The dashboard never retries an uncertain decision or answer automatically.

For a Codex MCP request, **MCP 도구 실행 승인 대기** shows the server,
tool and visible arguments. **이번만 허용** accepts one tool call and
**거절** cancels it. A warning marks abbreviated arguments. The full
arguments still apply. The dashboard requires the same single-field
Allow/Cancel form with Allow highlighted. An abbreviated request also
requires a matching tool call in the transcript. If the form cannot be
verified, inspect it in **전체 보기**.

In Claude, type `/model` to open **답할 질문** even before the first reply.
Pick a model from the live list and press **이 세션에 적용**. The dashboard
uses **s** to keep the default for new sessions unchanged. If Claude warns
that it must read the conversation again, choose **변경 확인** or **취소**
in the same panel. Use **선택창 닫기** to leave the picker without applying
a change. Typing a number in the prompt box while the picker is open leaves
the draft in place.

Opening Codex `/model` adds one item to **답할 질문**, even when the agent has
no pending questions. Choose a model, click **추론 강도 선택**, then choose
the effort and click **이 세션에 적용**. The panel follows the live CLI list
and uses the session-only **s** shortcut. **이전 목록** and **다음 목록**
page through longer lists. For menus with no supported actions, including
permissions, use **전체 보기에서 선택** to make the choice in the terminal.

Select a choice or use **기타 · 직접 입력 (Other)** for your own answer.
Questions without options open directly in a text box. Enter sends the
selected answers and Shift+Enter starts a new line. The native Codex picker
keeps line breaks. Claude's picker and the one-line compatibility format
convert them to spaces.

Click a selected radio option again to submit the selected answers. Clicking
a checked box again clears it. All shortcuts respect the same validation as
**답변 보내기**. The button sits below short lists and stays visible while
long lists scroll.

- For Codex, the panel collects acknowledged `request_user_input_async`
  questions. Select one or several. With a live queue the dashboard checks
  the question, choices and selected row before submitting each answer
  through Codex. It accounts for inline code, emphasis and links as Codex
  displays them. Commands, link destinations and text typed into **Other**
  still have to match. If a check fails, open **전체 보기** to verify the
  remaining questions before trying again.
  If the queue is closed and the session still has pending
  questions, the dashboard sends the selected answers in one message.
  Answers submitted in the main view also clear the corresponding items
  in the side panel. Drafts on remaining questions stay in place. Use
  **숨기기** to dismiss a question you answered elsewhere and **다시 표시**
  to bring it back while it is still pending. If Codex already has a
  question open in the terminal, **질문 보기** reveals it without sending
  a key. You can then submit, skip or move to another question.
- For Claude, select answers to the entire active `AskUserQuestion` group.
  Each question shows its tab name and options. Checkboxes allow multiple
  selections. The dashboard reads both the current **Ask** layout and the
  older checkbox tabs. It checks each page against the current conversation
  and verifies the selected answers before confirming a group. For a single
  checkbox question it verifies the checkmarks and focused **Submit** button.
  If a question is already being edited or the conversation and screen
  disagree, the panel explains why it paused. Use **질문 새로고침** to recheck
  or **전체 보기에서 확인** to inspect the terminal.
- Ordinary numbered lists and other permission prompts stay in the terminal.
  **결과 질문** remains a separate conversation about a result.

The reader, model controls, question views and document viewer were inspired by
[kangy23/ctb-dashboard](https://github.com/kangy23/ctb-dashboard/tree/35511959b443a4e051037a4c4ce4ad2659035726).

### Open or download a file from an answer

Click an image, table or document link in a result to open the exact file in
**그림·표**. This clears the panel filters and pins the selection. Local links
in a follow-up answer also open in the panel. Web links open in a new tab.
Markdown heading links and PDF links ending in `#page=2` open at that position.
Self-contained HTML runs in an isolated frame with inline scripts, styles
and embedded images and fonts. External resources and navigation out of the
dashboard are blocked in this preview. Links in a report grant no file access.
If the frame does not respond, the panel tries once more. For HTML reports,
it can still show the document with scripts disabled. Choose **다시 시도** to
retry the interactive preview or use the download arrow to save the original.

Links labelled **다운로드** or **Download** save the original file directly.
Office attachments such as HWPX and HWP also download directly. In a preview,
the download arrow saves the selected file or revision. For a table inside
a Markdown report, this saves the whole report. The download limit is
100 MiB for PDFs and 64 MiB for other formats.

All reads require the device token. The client sends opaque IDs. Project
previews normally stay inside the active checkout. A download in a recorded answer
can also name an absolute document, spreadsheet, image or archive under the
configured projects root or `~/Downloads`. The server rechecks that exact
answer, file and version on each such download. These attachments stay out
of the project catalogue. Symlinks and hidden files are excluded.

An absolute link to another registered worktree of the same Git repository
can open a document even outside the projects folder. The dashboard checks
the registration and common Git directory on every read. The current answer's
links also appear in **그림·표** while that answer is selected. No other
checkout is indexed or added to version history. Explicitly linked releases
under the same repository's hidden .omc folder can be opened from output
folders, published plans and commit-suffixed development bundles. Internal
state, logs and unpublished drafts remain hidden.

Recorded answers can also link by title to a file inside another project's
top-level `work`, `outputs`, `results`, `reports`, `artifacts` or `deliverables`
folder. The link must use an absolute path under the configured projects
root. HTML/HTM, PDFs, spreadsheets, Markdown, images and CSV/TSV files open
in the side panel. Shared HTML opens in the isolated preview and requires a
regular file owned by the dashboard user with a single hard link. Hidden
paths, credential names and nested repositories are excluded. A download
label cannot extend HTML access beyond these shared folders. Each page,
sheet and download is checked against the source answer. These files have
no local version history. If the file changes, choose **답변 링크 새로고침**
and select the updated link to open the new version.

#### Files in the server user's home directory

From a saved Claude or Codex final answer, select a direct link to a regular
file below the dashboard account's home directory. The label includes the
actual parent folder and filename. **ⓘ** shows the original path and the
action or reason for refusal. **경로 복사** copies the path without opening
the file. If copying is blocked, select the displayed text instead. A missing
file may have moved. If a preview or download is stale, choose **답변 링크
새로고침**, check the path and select the new version.

- Absolute paths, `~/`, local `file:///`, `sandbox:/` and linked images work.
  Encode spaces as `%20` or enclose the Markdown destination in angle brackets.
  Relative paths still refer to the active checkout. The server considers the
  first 128 distinct local links after sanitizing the final answer. Prompts,
  tool output, progress notes and the separate question chat grant no additional
  home access.
- PDFs preview and download up to 100 MiB. HTML/HTM, MD/Markdown, CSV/TSV,
  XLSX/XLS/XLSM/XLSB, PNG, JPG/JPEG, GIF, WebP and SVG preview up to 16 MiB.
  Larger files of those types up to 64 MiB, explicit download links, ZIP,
  HWP/HWPX, DOC/DOCX, PPT/PPTX, ODT, ODS and ODP use original downloads.
  A size notice appears above the applicable limit.
- This rule requires a single link and the dashboard user's ownership.
  Hidden paths, excluded folders such as logs and caches, credential names,
  key directories, symlinks, special files and unregistered Git checkouts
  are excluded. The project, worktree and shared-output rules above take
  priority. A failed project check cannot fall back to home access.
- No home directory scan or preview is triggered by displaying a link.
  Home attachments stay out of the project catalogue and snapshot history.
  Every page, sheet and download rechecks the session, conversation, saved
  answer, path and file version. The dashboard discards an in-flight read
  when the file or its containing path changes.
- Devices sharing a control token have the same access. Name checks cannot
  recognize private data inside an ordinary report. To withdraw this extra
  access, set `CTB_HOME_ANSWER_FILES=0` in the dashboard service environment
  and restart the dashboard. This also invalidates previously issued home
  file IDs. Existing project links and the Worklog exception remain available.

In Worklog sessions, a recorded answer can open an offline HTML preview
linked directly under `~/.local/state/worklog/session-resume-YYYYMMDD/reader/`.
The link must name a specific `.html` or `.htm` file by absolute path.
The server rechecks the answer and file version for each preview or download.
The reader folder stays out of the project catalogue and version history.

### Browse figures, tables and earlier values

Choose **자료** in the console header, then **그림·표**. With a saved control token, the
panel initially opens on wide desktops. Drag its left divider, double-click
to restore the default width, or focus the divider and use the arrow keys.
The browser remembers the desktop width and open state. Small screens use a
full-screen view.

- The visible **그림·표** tab checks for changes every four seconds. Click an item to
  keep reading it, then **최신 보기** to resume following new results. Search
  by caption, path, agent, date or format. The list is shared across agents
  in the same checkout.
- The panel reads assistant Markdown tables and linked figures in local
  interactive Codex and Claude transcripts and the final answers of Codex
  exec runs. It also finds PNG, JPEG, WebP,
  GIF, SVG, PDF, Excel, UTF-8 CSV and TSV files and Markdown report tables. Save outputs
  in folders such as `figures/`, `tables/`, `outputs/`, `results/` or `reports/`
  for automatic discovery. Hidden folders, dependencies and symlinks are
  excluded. Codex visualize references use the locally installed renderer
  and an isolated frame.
- Select **문서** to browse PDFs and linked HTML or Markdown documents.
  Use **미리보기 확대** on a single PDF or HTML report to fill the console.
  This pins the file so a newer result won't interrupt your reading.
  Press **Esc** or use the back arrow to return to the list.
- Use **← / →** or **Page Up / Page Down** to move between PDF pages or
  through a long HTML report one screen at a time. **Home** and **End** go
  to the beginning and end. With the document focused, **Space** advances
  and **Shift+Space** goes back. HTML slides keep their own keyboard controls.
  **+** and **−** zoom in and out. **0** fits a PDF page or resets HTML to 100%.
- Expanded PDFs start at page width for portrait pages and fit the page
  for landscape slides. Choose **너비** (**W**) or **맞춤** (**0**) to keep your
  preferred fit as you turn pages. Enter a page number to jump directly.
  Images and PDFs also support click to zoom, drag to pan, pinch,
  Ctrl/Cmd + wheel and **1** for actual size.
- Under **표**, open an Excel file (`.xlsx`, `.xls`, `.xlsm` or `.xlsb`)
  and select a visible worksheet. The viewer shows saved cell values and
  preserves worksheet coordinates. Uncached formulas may be blank. It runs
  no macros or formulas. A separate process with memory and time limits
  renders each PDF page to PNG or extracts an Excel sheet as text.
- Pick a date in the version menu, then **현재와 비교**. To compare two
  different results, select one and click **비교** beside the other. This
  works across messages and files from both agents. For tables with
  matching columns and unique row labels in the same order, changed cells
  are highlighted. Use expand to compare side by side on desktop.
- Versions include up to 30 Git changes at the current file path and
  snapshots taken when previewing files up to 16 MiB. For larger PDFs,
  the worker reads pages directly from a checked file descriptor. While the panel is open, each
  scan also saves up to eight new or changed images, PDFs, workbooks or delimited files from
  the last five minutes, up to 8 MiB combined. The local cache under
  `$CTB_STATE_DIR/artifacts/versions.sqlite3` holds at most 12 versions
  per file and 128 MiB of file contents overall. Snapshots can include
  whole source files. Unrecorded overwrites between scans cannot be recovered.
- Preview limits are 100 MiB per PDF including Git revisions, 16 MiB for other
  files and 2 MiB for Markdown discovery. Tables show up to 500 rows
  including the header and 60 columns. Long cells and large tables
  are clipped with a notice. The catalogue lists up to 2,000 items per checkout.

### Features

- **Real-time monitoring**: Polls tmux sessions every few seconds
- **State detection**: Detects WORKING, IDLE, WAITING_INPUT, ERROR, CONTEXT_LIMIT states
- **Fresh completion glow**: Amber pulse animation when a session finishes work
- **Pin sessions**: Pin important sessions to the top of the grid
- **Browser notifications**: Optional alerts when pinned sessions complete work
- **PWA support**: Installable as a Progressive Web App on mobile/desktop
- **Remote control**: Send keys/prompts to sessions from the dashboard, gated by a shared secret (see `CTB_CONTROL_SECRET` below)

## API Endpoints

| Endpoint | Description |
|---|---|
| `GET /` | Dashboard HTML |
| `GET /api/sessions` | JSON snapshot of all session states |
| `GET /api/sessions/stream` | SSE stream of state changes |
| `GET /api/health` | Health check |
| `POST /api/sessions/{name}/peer` | Open the other agent in the same checkout |
| `GET /api/sessions/{name}/controls` | Read the current model, usage, live menu, pending choices, shell or MCP approval and target ID |
| `POST /api/sessions/{name}/model` | Apply a model to that target or resolve a pending Claude confirmation |
| `POST /api/sessions/{name}/model-menu` | Navigate the live Claude or Codex model picker or a Codex usage report |
| `POST /api/sessions/{name}/answer-choice` | Submit the selected question IDs and option indices to that target |
| `POST /api/sessions/{name}/command-approval` | Send `approve_once` or `deny` with the matching target and single-use approval ID. Changed or expired prompts return 409 |
| `GET /api/sessions/{name}/turns` | List this session's requests and answer states. Pass the last revision as `since` to check for updates |
| `GET /api/sessions/{name}/turns/{id}` | Fetch the selected request, its answer and question context. Stopped or incomplete requests may also include `last_progress` for display |
| `POST /api/sessions/{name}/turns/{id}/context` | Preview the version, recipient and selected source ranges |
| `POST /api/sessions/{name}/turns/{id}/context/search` | Search the active version of this result locally |
| `GET /api/sessions/{name}/turns/{id}/context/source/{entry}/{code}` | Verify and open one sent source |
| `GET /api/sessions/{name}/turns/{id}/context/status/{send_id}` | Check delivery without another provider call |
| `POST /api/sessions/{name}/turns/{id}/question` | Send the question, selection, preview fingerprint and unique send ID. Stale material returns 409 |
| `POST /api/question-search` | Read a page of follow-ups. The private search terms stay in the request body. Optional filters include `session`, `archived` and `before` |
| `GET /api/sessions/{name}/turns/{id}/questions/{entry}` | Preview a single verified exchange. Archived items require `archived=true` |
| `GET /api/sessions/{name}/artifacts` | List results, optionally with `since` set to the previous fingerprint |
| `GET /api/sessions/{name}/artifacts/{id}` | Preview a result or a listed `revision`. Choose a PDF `page` starting at 1 or an Excel `sheet` by name |
| `GET /api/sessions/{name}/artifacts/{id}/download` | Download the original. Answer attachments require the matching `turn` on previews and downloads |
| `GET /api/sessions/{name}/artifacts/{id}/history` | Earlier saved and Git versions for that file |

The peer, controls, model, history, question, answer and artifact endpoints require the `X-CTB-Secret` header, including
read requests. The panel sends opaque item IDs. The server resolves paths
for project files only within the verified checkout.

## Configuration (environment variables)

Nothing below is required to start the dashboard — every one of these has a
default, and features that depend on an unset one just degrade (reviewed
below). Set them via your shell, a `.env` loaded by systemd's
`EnvironmentFile`, or any process manager.

| Variable | Default | Purpose |
|---|---|---|
| `CTB_CONTROL_SECRET` (alias `CTB_FOCUS_SECRET`) | *(unset)* | **Required for any write.** Every mutating endpoint (send keys, send prompt, delete, create session, etc.) requires this value in the `X-CTB-Secret` header. Unset disables those endpoints entirely rather than leaving them open. |
| `CTB_QUESTION_CONTEXT_DISABLED` | *(unset)* | Disable saved follow-ups for `codex`, `claude` or `all`. Current-result questions and existing history remain available. |
| `CTB_HOME_ANSWER_FILES` | `1` | Allow directly linked home documents in authenticated saved answers. Set to `0` to disable this rule. |
| `CTB_REVIEW_SECRET` | *(unset)* | Shared secret for the `/review` PI-review-gate route. Unset makes `/review` return 403. |
| `CTB_BIND_HOST` | `0.0.0.0` | Interface to bind. Left at `0.0.0.0` by default because hard-binding to an interface that isn't up yet at boot loops forever under `systemd Restart=always`; use a firewall to restrict LAN access instead (see `deploy/firewall-8420.sh` in the repo root). |
| `CTB_BIND_PORT` | `8420` | Port to listen on. On start the server kills a previous **ctb-dashboard** listening on this port (never any other program); if something else holds it, startup fails with EADDRINUSE. Phone home-screen bookmarks and the VSCode extension expect 8420. |
| `CTB_PROJECTS_ROOT` | `~/projects` | Root directory containing your project folders; used by session creation and the PI review gate. |
| `CTB_PSTATUS_DIR` | `~/projects/project-status` | Optional sibling project providing a `scanner` module used by the PI review gate to find report artifacts. If missing, the gate's report lookup silently returns nothing instead of failing to import. |
| `CTB_STATE_DIR` | `~/.claude-ops` | Where dashboard state (pins, review overlays, audit log, etc.) is persisted. |
| `CTB_REVIEW_OVERLAY_DIR` | `~/.claude-ops` | Where PI review overlay files are written. |
| `CTB_REVIEW_OVERLAY_LOCK_TIMEOUT` | `10` | Seconds to wait for the review overlay file lock. |
| `CTB_CONTROL_AUDIT_LOG` | `~/.claude-ops/control-audit.log` | JSONL audit log of every mutating request. |
| `CTB_CONTROL_RATE_MAX` / `CTB_CONTROL_RATE_WINDOW` | `30` / `60` | Rate limit for control endpoints (max events per window-seconds). |
| `CTB_PROJECT_READ_RATE_MAX` / `CTB_PROJECT_READ_RATE_WINDOW` | `120` / `60` | Rate limit for project-read endpoints. |
| `CTB_UPLOAD_RATE_MAX` / `CTB_UPLOAD_RATE_WINDOW` | `60` / `60` | Rate limit for file uploads. |
| `CTB_UPLOAD_MAX_BYTES` | `25 MiB` | Max size of a single uploaded file. |
| `CTB_UPLOAD_DIR_MAX_BYTES` | `300 MiB` | Max total size of an upload directory. |
| `CTB_UPLOAD_CONCURRENCY` | `4` | Max concurrent uploads. |
| `CTB_UPLOAD_TIMEOUT` | `120` | Seconds before an upload receive times out. |
| `CTB_CLAUDE_BIN` | `claude` | Binary used to launch Claude Code in a new session. |
| `CTB_CODEX_BIN` | `~/bin/codex` if present, otherwise `codex` | Binary used to launch Codex in a new session. |
| `CTB_DASHBOARD_URL` | *(unset)* | Base URL used to build "open in dashboard" deep links in push notifications. |
| `CTB_PUSH_SUBJECT` | *(unset)* | VAPID subject (`mailto:` or `https:`) for web push notifications; push is disabled without a valid one. |
| `CTB_DEFAULT_REVIEWER_ID` | *(unset)* | Default reviewer id used by the PI review gate when none is supplied. |
| `CTB_STT_DAILY_SECONDS` | `1800` | Daily speech-to-text quota, in seconds. |

Two integrations degrade gracefully instead of being required:

- **oh-my-claudecode `.omc/` state** — if a project has it, the dashboard can show task/plan info from it; if not, those UI elements are simply empty.
- **project-status scanner** (`CTB_PSTATUS_DIR`) — if the sibling `project-status` project isn't present, the PI review gate's "latest report" lookup returns nothing instead of crashing on import.

## Running as a systemd user service

Minimal unit, adapted from `deploy/ctb-dashboard.service` in the repo root
(paths genericised):

```ini
[Unit]
Description=ctb-dashboard (port 8420)
After=network.target

[Service]
Type=simple
WorkingDirectory=/path/to/ctb-dashboard
EnvironmentFile=-/path/to/.env
ExecStart=/path/to/venv/bin/ctb-dashboard
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
```

> **Warning:** `systemd`'s `EnvironmentFile` does **not** strip inline
> comments. `KEY=value  # comment` puts `  # comment` into the value
> literally. Put comments on their own line.

Enable with:

```bash
systemctl --user enable --now ctb-dashboard.service
```

## Security notes

- The server binds `0.0.0.0` by default (see `CTB_BIND_HOST` above). Put it
  behind a firewall or a private network (e.g. Tailscale) rather than
  exposing it directly — see `deploy/firewall-8420.sh` in the repo root for
  an example of verifying that posture.
- Every endpoint that changes state requires `CTB_CONTROL_SECRET` via the
  `X-CTB-Secret` header. Leaving it unset disables those endpoints rather
  than leaving them open, but you should still set it once you expose the
  dashboard beyond localhost.
- `CTB_REVIEW_SECRET` gates the separate `/review` route the same way.

## License

MIT
