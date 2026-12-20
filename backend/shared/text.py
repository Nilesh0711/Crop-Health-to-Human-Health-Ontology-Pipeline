"""Literal normalization and surface-span matching shared by parsing and extraction."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


SPACE_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class SurfaceToken:
    text: str
    start: int
    end: int


def source_match_tokens(source, wanted=()):
    """A matching-only view; offsets still address the untouched source text.

    Join a spaced/line-wrapped hyphen only when the requested word supplies
    exactly the same letters. Ordinary compounds and numerical signs stay raw.
    """
    tokens = [SurfaceToken(unicodedata.normalize('NFKC', m[0]).casefold(), m.start(), m.end())
              for m in re.finditer(r'\w+', source)]
    result, index, wanted = [], 0, set(wanted)
    while index < len(tokens):
        left = tokens[index]
        if index + 1 < len(tokens):
            right = tokens[index + 1]
            if (len(left.text) >= 2 and len(right.text) >= 2 and left.text.isalpha() and right.text.isalpha()
                    and left.text + right.text in wanted
                    and re.fullmatch(r'(?:\s+-\s+|-\s*[\r\n]+\s*)', source[left.end:right.start])):
                result.append(SurfaceToken(left.text + right.text, left.start, right.end))
                index += 2
                continue
        result.append(left)
        index += 1
    return result


def normalized(value: str) -> str:
    return SPACE_RE.sub(" ", value).strip().casefold()


def word_count(text: str) -> int:
    return len(re.findall(r"\w+", text))


def anchored_quote(source_text: str, proposed_quote: str) -> str | None:
    """Return the exact extracted-text span when all quote words occur in order."""
    words = re.findall(r"\w+", unicodedata.normalize("NFKC", proposed_quote))
    if len(words) < 5:
        return None
    pattern = r"(?<!\w)" + r"\W+".join(re.escape(word) for word in words) + r"(?!\w)"
    match = re.search(pattern, source_text, flags=re.IGNORECASE)
    return source_text[match.start():match.end()] if match else None


def head_token_matches(w_source: str, w_wanted: str) -> bool:
    """Check exact match or conservative regular English singular/plural head-noun match."""
    if w_source == w_wanted:
        return True
    if len(w_source) >= 4 and len(w_wanted) >= 4:
        if w_source == w_wanted + "s" or w_wanted == w_source + "s":
            return True
        if w_source == w_wanted + "es" or w_wanted == w_source + "es":
            return True
        if (w_source.endswith("ies") and w_source[:-3] + "y" == w_wanted) or (w_wanted.endswith("ies") and w_wanted[:-3] + "y" == w_source):
            return True
    return False


def _scientific_marks(value):
    """Matching-only punctuation that must not disappear with word tokenization."""
    value = unicodedata.normalize('NFKC', value).replace('−', '-').replace('–', '-').replace('‑', '-')
    return re.findall(r'[+±<>=≤≥]|(?<=\d)\.(?=\d)|(?<=\d)-|-(?=\s*\d)', value)


def _guarded_surface(source, proposed, start, end):
    # Token offsets omit unary signs and trailing ionic charges. Include them
    # for comparison and return the original signed/charged span, never a rewrite.
    if source[start:start + 1].isdigit():
        prefix = re.search(r'[+±−<>≤≥-]\s*$', source[:start])
        if prefix:
            start = prefix.start()
    suffix = re.match(r'[+−-](?!\w)', source[end:])
    if suffix:
        end += suffix.end()
    span = source[start:end]
    return span if _scientific_marks(span) == _scientific_marks(proposed) else None


def source_surface_mention(source_text: str, proposed_mention: str) -> str | None:
    """Return a verbatim source mention when its words occur consecutively.

    Extraction is allowed to use a canonical entity name for graph merging, but
    it must also supply the exact surface mention it relied on.  This prevents
    an attractive paraphrase (or a CamelCase label) from becoming the only
    evidence anchor for a claim.
    """
    mention_words = re.findall(r"\w+", unicodedata.normalize("NFKC", str(proposed_mention or "")), flags=re.UNICODE)
    if not mention_words:
        return None
    source = str(source_text or "")
    wanted = [word.casefold() for word in mention_words]
    for requested in ((), wanted):
        tokens = source_match_tokens(source, requested)
        available = [token.text for token in tokens]
        for index in range(len(available) - len(wanted) + 1):
            if available[index:index + len(wanted)] == wanted:
                span = _guarded_surface(source, proposed_mention, tokens[index].start, tokens[index + len(wanted) - 1].end)
                if span:
                    return span
        for index in range(len(available) - len(wanted) + 1):
            sub = available[index:index + len(wanted)]
            if sub[:-1] == wanted[:-1] and head_token_matches(sub[-1], wanted[-1]):
                span = _guarded_surface(source, proposed_mention, tokens[index].start, tokens[index + len(wanted) - 1].end)
                if span:
                    return span
    return None


_ENTITY_QUOTE_TRANS = str.maketrans({'‘': "'", '’': "'", '“': '"', '”': '"', '–': '-', '—': '-'})
_IRREGULAR_KEEP_S = frozenset({'phosphorus', 'potassium', 'calcium', 'magnesium', 'humus', 'status', 'diabetes'})
_STEM_STOP = frozenset(
    'a an the at of for from to in on by under as and or is was has have had were with that its than more significantly'.split()
)


def _singularize_token(token: str) -> str:
    if len(token) <= 3 or token in _IRREGULAR_KEEP_S:
        return token
    if token.endswith('ies') and len(token) > 4:
        return token[:-3] + 'y'
    if token.endswith(('sses', 'shes', 'ches', 'xes', 'zes')) and len(token) > 5:
        return token[:-2]
    if token == 'potatoes':
        return 'potato'
    if token.endswith('oes') and len(token) > 4:
        return token[:-2]
    if token.endswith('s') and not token.endswith(('ss', 'us', 'is', 'ics')):
        return token[:-1]
    return token


def normalize_entity_label(text: str | None) -> str:
    """Normalize surface wording for matching without mutating stored mentions."""
    cleaned = str(text or '').translate(_ENTITY_QUOTE_TRANS).casefold()
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()
    if not cleaned:
        return ''
    tokens = []
    for raw in cleaned.split(' '):
        if '-' in raw:
            parts = [_singularize_token(p) for p in raw.split('-')]
            tokens.append('-'.join(parts))
        else:
            tokens.append(_singularize_token(raw))
    return ' '.join(tokens)


def stem_words(text: str) -> set[str]:
    """Extract normalized alphanumeric stems for lightweight vocabulary overlap matching."""
    words = re.findall(r'[a-z0-9]+', str(text or '').casefold())
    collapsed = {
        word.removesuffix('s') if len(word) > 3 and not word.endswith('ss') else word
        for word in words
        if word not in _STEM_STOP
    }
    return {
        re.sub(r'(ingly|ing|ed|ion|e)$', '', word) if len(word) > 4 else word
        for word in collapsed
    }
