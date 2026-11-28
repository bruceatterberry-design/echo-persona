"""Coding requests (2026-11-19, the owner): "use the fallback model for coding tasks".

When a message is plainly a programming request, Echo answers it with `llm.code_model` (config/echo.yaml, llama3.1:8b) instead of the
everyday model. Everything else is unchanged. Deliberately strict: a word like "bug" alone (a Volkswagen Bug) or "program" (a TV program)
does not count. Only the words are looked at; nothing leaves the Mac.
"""
from __future__ import annotations

import re

_LANG = r"(?:python|javascript|typescript|java|kotlin|swift|rust|golang|c\+\+|c#|php|ruby|perl|bash|shell|powershell|sql|html|css|regex|regular expression|json|yaml|dockerfile|lua|matlab|vba|excel formula|react|node(?:\.js)?|django|flask|git)"
_CODE_WORDS = r"(?:code|script|function|method|class|program|app|query|snippet|macro|algorithm|api|endpoint|module|library|bot|command|test|unit test|loop)"
_PATTERNS = [
    r"```",                                                                                                  # a pasted code block
    rf"\b(?:write|create|make|build|generate|give me|code|program|show me|need|draft)\b[^.?!\n]{{0,40}}\b{_LANG}\b",
    rf"\b(?:write|create|make|build|generate|code|program|draft)\b[^.?!\n]{{0,30}}\b(?:a|an|the|some|me a)\s+{_CODE_WORDS}\b",
    rf"\b(?:fix|debug|refactor|optimi[sz]e|review|explain|convert|port|rewrite|comment)\b[^.?!\n]{{0,25}}\b(?:my|this|the|that)\s+(?:\w+\s+)?(?:code|script|function|program|query|class|regex|snippet|{_LANG})\b",
    rf"\b(?:in|using|with)\s+{_LANG}\b[^.?!\n]{{0,40}}\b(?:how|write|do|make|loop|sort|parse|read)\b",
    rf"\bhow (?:do|can|would|should) (?:i|we|you)\b[^.?!\n]{{0,40}}\b(?:in|with|using)\s+{_LANG}\b",
    r"\b(?:traceback|stack ?trace|syntax error|compile error|compiler error|segfault|null pointer|undefined is not|exception was|npm error|pip install|git (?:commit|merge|rebase|push|pull)|unit tests?|pull request)\b",
    r"\b(?:regex|regular expression)\b[^.?!\n]{0,30}\b(?:match|find|extract|pattern|for)\b",
    r"\b(?:sql|database) (?:query|statement|table|schema)\b",
]
_RX = [re.compile(p, re.I) for p in _PATTERNS]


def is_coding(text: str) -> bool:
    t = text or ""
    return len(t) > 8 and any(r.search(t) for r in _RX)
