"""Thread-safe conversational follow-up memory per session_id."""

import re
from collections import OrderedDict
from threading import Lock
from typing import Any

_FOLLOWUP_CUE_RE = re.compile(
    r"\b(those|that|them|these|above|previous|earlier|same|only|filter|exclude|instead|now|drill\s+down|break\s+down|top\s+\d+\s+of)\b",
    flags=re.IGNORECASE,
)


class SessionMemoryStore:
    """In-memory bounded multi-turn conversation store keyed by session_id."""

    def __init__(self, max_sessions: int = 100, max_turns: int = 6) -> None:
        self._lock = Lock()
        self._max_sessions = max_sessions
        self._max_turns = max_turns
        self._sessions: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()

    def get_history(self, session_id: str, limit: int = 4) -> list[dict[str, Any]]:
        sid = (session_id or "").strip()
        if not sid:
            return []
        with self._lock:
            turns = list(self._sessions.get(sid, []))
            return turns[-limit:]

    def append_turn(self, session_id: str, turn: dict[str, Any]) -> int:
        sid = (session_id or "").strip()
        if not sid:
            return 0
        with self._lock:
            history = list(self._sessions.get(sid, []))
            history.append(turn)
            if len(history) > self._max_turns:
                history = history[-self._max_turns :]
            self._sessions[sid] = history
            self._sessions.move_to_end(sid)
            while len(self._sessions) > self._max_sessions:
                self._sessions.popitem(last=False)
            return len(history)

    def clear_session(self, session_id: str) -> bool:
        sid = (session_id or "").strip()
        if not sid:
            return False
        with self._lock:
            return self._sessions.pop(sid, None) is not None


def is_followup_question(question: str, history: list[dict[str, Any]]) -> bool:
    """Detect whether the prompt builds on a prior turn rather than starting fresh."""
    if not history:
        return False
    lower = (question or "").strip().lower()
    if any(cue in lower for cue in ("across all", "all databases", "all sources")):
        return False
    return bool(_FOLLOWUP_CUE_RE.search(lower))


def format_conversation_context(history: list[dict[str, Any]]) -> str:
    """Render compact prior-turn context for LLM routing, query generation, and synthesis."""
    if not history:
        return ""
    lines = ["Recent Conversation Context:"]
    for idx, turn in enumerate(history[-3:], start=1):
        srcs = ", ".join(turn.get("source_labels", [])) or "none"
        sql_hint = next(iter((turn.get("sql_by_source") or {}).values()), "")
        lines.append(f"- Turn {idx} Question: {turn.get('question', '')}")
        lines.append(f"  Sources: [{srcs}]")
        if sql_hint:
            lines.append(f"  SQL used: {sql_hint[:240]}")
        if turn.get("answer_preview"):
            lines.append(f"  Summary: {turn['answer_preview'][:240]}")
    return "\n".join(lines)


_SESSION_MEMORY = SessionMemoryStore()


def get_session_memory() -> SessionMemoryStore:
    """Return the singleton thread-safe SessionMemoryStore."""
    return _SESSION_MEMORY
