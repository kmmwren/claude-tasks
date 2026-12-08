"""criteria: where a brief's Success criteria section sits and which of its lines are criteria.

A leaf module so `done_guard` and `vendor_evidence` can both read the section without importing each other.
Stdlib only.
"""

import re

SECTION = re.compile(r"^## Success criteria\n(.*?)(?=^## |\Z)", re.M | re.S)
_BULLET = re.compile(r"^\s*- \[[ xX]\].*$", re.M)


def criteria_lines(text: str) -> list[str]:
    """The `- [ ]` and `- [x]` lines of the Success criteria section, in order; comments and prose are not criteria."""
    section = SECTION.search(text)
    return _BULLET.findall(section.group(1)) if section else []
