"""What a brief's work is, from its `work-kind:` frontmatter; how much product code is left follows."""

import enum


class WorkKind(enum.Enum):
    FEATURE = "feature"
    FIX = "fix"
    PROVE = "prove"
    OLD_SETUP = "old-setup"
    DOCS = "docs"
    TOOLING = "tooling"
    DELIVERED = "delivered"
    UNCLASSIFIED = "unclassified"

    @classmethod
    def of(cls, text: str) -> "WorkKind":
        """A missing or unrecognised value is unclassified, so a typo shows up instead of vanishing."""
        try:
            return cls(text.strip())
        except ValueError:
            return cls.UNCLASSIFIED

    @property
    def is_product_code(self) -> bool:
        return self in _PRODUCT_CODE


_PRODUCT_CODE = frozenset({WorkKind.FEATURE, WorkKind.FIX})
