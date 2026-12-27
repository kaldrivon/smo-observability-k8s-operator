"""probableCause in one form, whichever interface or spelling it came with.

3GPP TS 28.111 (Annex B, Release 18) names the probable causes in capitals (THRESHOLD_CROSSED); ITU-T X.733,
TMF642 and older 3GPP releases write the same causes in camelCase (thresholdCrossed), and spellings differ between
British and American (the enumeration has UNAUTHORISED_ACCESS_ATTEMPT but SYNCHRONIZATION_SOURCE_MISMATCH): both
spellings of a word count as one, and the label is always the enumeration's own name. A management system may
send either, change between them on an upgrade, or send its own string or an integer (TS 28.111 allows both).

- `cause_key` compares causes: two spellings of one cause give the same key.
- `cause_label` is the form shown and used as the `probable_cause` label: the Annex B name when the cause is one of
  them, INDETERMINATE when there is none, anything else unchanged.
The alarm itself keeps the text exactly as received (events, alarm details)."""
from __future__ import annotations

import re

from .probable_causes_annex_b import ANNEX_B_NAMES

NO_CAUSE = "INDETERMINATE"
_NONE = {"", "unspecified", "indeterminate", "none", "null"}
# British and American spellings of the same word count as one (applied to both sides of every comparison)
_SPELLING = [(re.compile(r"ization"), "isation"), (re.compile(r"ized"), "ised"), (re.compile(r"izing"), "ising"),
             (re.compile(r"ize"), "ise"), (re.compile(r"yzer"), "yser"), (re.compile(r"center"), "centre"),
             (re.compile(r"behavior"), "behaviour"), (re.compile(r"color"), "colour")]


def _fold(text: str) -> str:
    k = re.sub(r"[^a-z0-9]", "", text.lower())
    for pat, rep in _SPELLING:
        k = pat.sub(rep, k)
    return k


_BY_KEY = {_fold(n): n for n in ANNEX_B_NAMES}


def cause_key(raw) -> str:
    """The same for every spelling of one cause; NO_CAUSE for none."""
    text = "" if raw is None else str(raw).strip()
    if text.lower() in _NONE:
        return NO_CAUSE
    if text.lstrip("-").isdigit():
        return text                                    # an integer cause: only equal to itself
    k = _fold(text)
    return _BY_KEY.get(k, k)


def cause_label(raw) -> str:
    """The Annex B name for one of the standard causes, NO_CAUSE for none, otherwise the text unchanged."""
    text = "" if raw is None else str(raw).strip()
    if text.lower() in _NONE:
        return NO_CAUSE
    return _BY_KEY.get(_fold(text), text)
