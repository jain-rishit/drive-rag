"""Resolve an LLM draft to original sentences, so only source wording is displayed."""

import re
from difflib import SequenceMatcher

from app.types import Hit

_BOUNDARY = re.compile(r"(?<=[!?])\s+|(?<!\b\w\.\w\.)(?<=\.)\s+|\n{2,}|(?<=\w)\n(?=[A-Z])")


def _sentences(text: str):
    for line in _BOUNDARY.split(text.strip()):
        sentence = " ".join(line.split())
        words = re.findall(r"\w+", sentence.casefold())
        if words:
            yield sentence, words


def verify(draft: str, refs: list[int], hits: list[Hit]) -> list[tuple[str, Hit]]:
    """Align each proposed sentence with a cited source or abstain.

    A lead-in or a small paraphrase can change. Even then, return the entire original
    sentence (including negations). Never emit a model's unsupported wording.
    """
    if not refs or any(n < 1 or n > len(hits) for n in refs):
        return []
    candidates = [
        (sentence, words, hits[n - 1])
        for n in dict.fromkeys(refs)
        for sentence, words in _sentences(hits[n - 1].chunk.text)
    ]
    verified = []
    for _, proposal in _sentences(draft):
        best = None
        best_score = 0.0
        for sentence, words, hit in candidates:
            if proposal == words:
                best = sentence, hit
                break
            # Only align near-verbatim sentences; short answers must match exactly.
            if min(len(proposal), len(words)) < 5:
                continue
            match = SequenceMatcher(None, proposal, words, autojunk=False).find_longest_match()
            score = match.size / max(len(proposal), len(words))
            if score >= 0.65 and score > best_score:
                best, best_score = (sentence, hit), score
        if best is None:
            return []
        if best not in verified:
            verified.append(best)
    return verified
