"""Plan 57 test helper, promoted to ``modules.autocount.write_back.fake_vendor`` (SS-AUTOCOUNT-SIMULATE:
the simulate mode serves the same in-memory vendor). Kept as a re-export so existing tests import unchanged."""

from modules.autocount.write_back.fake_vendor import (  # noqa: F401
    FAKE_HOST,
    FULL_ROW_KEYS,
    HEADER_SKIP_ON_EDIT,
    LINK_FIELDS,
    SPECS,
    Call,
    FakeAutoCountVendor,
    new_doc,
)
