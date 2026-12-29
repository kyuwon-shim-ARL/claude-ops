"""PreToolUse hook for a question asked in a copy of a conversation.

Removing tools from the copy instead would change the start of the request, and
nothing of the conversation could be reused from the prompt cache.
"""

import json
import sys

ALLOWED = ("Read", "Grep", "Glob")

if __name__ == "__main__":
    if json.load(sys.stdin)["tool_name"] not in ALLOWED:
        print(json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse", "permissionDecision": "deny",
            "permissionDecisionReason": "읽기 전용 질문입니다. 다른 방법으로 우회하지 말고 아는 내용으로 답하세요."}}))
