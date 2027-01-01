"""Frontend <-> backend AC_API_CAPABLE_ENTITY_TYPES parity (plan 22 S4 review S2).

``EntitySourceDialog`` (frontend) only offers the "AutoCount API" source for
an entity this build has a confirmed, observed vendor payload for -
``AC_API_CAPABLE_ENTITY_TYPES`` in ``autocount-meta.ts``. The backend enforces
the SAME set server-side via ``CompanyService.SEEDED_ENTITIES``
(``update_entity_config``'s 422 guard). The two copies must never drift - an
entity added to one without the other either lets the frontend offer a
guaranteed-to-fail switch, or has the backend silently refuse a switch the
frontend still shows as available. This test pins them together (the
``test_form_parity.py``/``test_frontend_defaults_parity`` precedent - read the
actual TS source, not a duplicated literal, so an edit to either side that
forgets the other fails LOUDLY here rather than drifting quietly.
"""
import re
from pathlib import Path

from modules.autocount.canonical.grn import ENTITY_GOODS_RECEIVED_NOTE
from modules.autocount.canonical.masters import ENTITY_STOCK_BALANCE
from modules.autocount.mapping import ENTITY_PROFILES
from modules.autocount.services.company_service import SEEDED_ENTITIES
from modules.autocount.services.etl_service import ETL_ENTITY_TYPES

TS_PATH = (
    Path(__file__).resolve().parents[2]
    / "service_frontend"
    / "app"
    / "(protected)"
    / "autocount"
    / "components"
    / "autocount-meta.ts"
)


def _string_array(src: str, const_name: str) -> set:
    """Members of `export const X: string[] = ['a', 'b'];` (single- or
    multi-line - the bracket body is matched non-greedily up to the first
    ``]``, which a flat string array never contains)."""
    match = re.search(rf"export const {const_name}[^=]*=\s*\[([^\]]*)\]", src, re.S)
    assert match, f"{const_name} array not found in autocount-meta.ts"
    return set(re.findall(r"'([a-z_]+)'", match.group(1)))


def test_ac_api_capable_entity_types_matches_the_backend_seeded_entities():
    src = TS_PATH.read_text()
    ts_capable = _string_array(src, "AC_API_CAPABLE_ENTITY_TYPES")
    assert ts_capable == set(SEEDED_ENTITIES)


def test_ac_sql_db_entity_types_is_every_extractable_entity_minus_grn():
    """Plan sprint-5/01 AC-01-17: a DB company's Add-entity picker offers EVERY
    entity a database task can extract AND mapping can shape - ``ENTITY_PROFILES``
    (= ``ETL_ENTITY_TYPES``) minus GRN, which has no Sorento path and an
    API-only envelope (AC-01-10), minus ``stock_balance`` (sprint-5/10 S5b),
    which is HTTP-only - no ``sql_db`` variant exists or is planned
    (AC-10-39/D4), the exact same "not every ``ETL_ENTITY_TYPES`` member is
    SQL-extractable" carve-out GRN already established. Ten with
    `shipping_order` (sprint-5/02, AC-02-10), eleven with `brand`
    (sprint-5/08, AC-08-31 - "a DB task can feed it too"); an entity added to
    either side without the other fails LOUDLY here.
    """
    from modules.autocount.canonical.masters import ENTITY_BRANCH, ENTITY_ITEM_CLASS, ENTITY_PAYMENT_TERM

    src = TS_PATH.read_text()
    ts_sql_db = _string_array(src, "AC_SQL_DB_ENTITY_TYPES")
    # sprint-5/14 section 11 (AC-14-40): `branch` is HTTP-only exactly like
    # `stock_balance` - it registers in ENTITY_PROFILES / ETL_ENTITY_TYPES but
    # has no `sql_db` variant, so the SQL picker set stays eleven.
    # Plan 37 (ITEM-CLASS-SS): `item_class` is HTTP-only too.
    # Plan 60 (SS-PAYMENT-TERMS): `payment_term` is HTTP-only too.
    excluded = {ENTITY_GOODS_RECEIVED_NOTE, ENTITY_STOCK_BALANCE, ENTITY_BRANCH, ENTITY_ITEM_CLASS, ENTITY_PAYMENT_TERM}
    assert ts_sql_db == set(ENTITY_PROFILES) - excluded
    assert ts_sql_db == set(ETL_ENTITY_TYPES) - excluded
    # AC-CANCEL-PULL: + cancel_sales_order / cancel_purchase_order /
    # consignment / consignment_return - fifteen. Plan 32: + the four billing
    # documents and ar_outstanding - twenty. SS-AR-KNOCKOFFS: + ar_knockoffs -
    # twenty-one. SS-GL-JOURNALS: + gl_journal_lines - twenty-two.
    # AR-DOCS-FEED-SS: + ar_documents - twenty-four (with gl_accounts).
    # AUTOCOUNT-USERS-SS: + external_user - twenty-five.
    # SS-RECEIVABLE-FEED: + receivable_accounts - twenty-six.
    assert len(ts_sql_db) == 26, (
        "AC_SQL_DB_ENTITY_TYPES must include shipping_order (AC-02-10), "
        "brand (AC-08-31), the four AC-CANCEL-PULL documents and the five "
        "plan-32 billing entities, ar_knockoffs, gl_journal_lines, gl_accounts and external_user - got "
        f"{len(ts_sql_db)}: {sorted(ts_sql_db)}"
    )
    for linked in (
        "cancel_sales_order", "cancel_purchase_order", "consignment", "consignment_return",
        "invoice", "cash_sale", "credit_note", "debit_note", "ar_outstanding",
        "ar_knockoffs", "ar_documents", "external_user", "receivable_accounts",
    ):
        assert linked in ts_sql_db, f"AC_SQL_DB_ENTITY_TYPES is missing {linked} (AC-CANCEL-PULL)"
    assert "shipping_order" in ts_sql_db, (
        "AC_SQL_DB_ENTITY_TYPES is missing shipping_order (AC-02-10)"
    )
    assert "brand" in ts_sql_db, (
        "AC_SQL_DB_ENTITY_TYPES is missing brand (AC-08-31)"
    )
    assert "branch" not in ts_sql_db, (
        "branch is HTTP-only (AC-14-40): it must never be offered on a DB company"
    )


# ── sprint-5/08 S3 extension (AC-08-17) ───────────────────────────────────────
#
# RED before the coder: ``modules.autocount.presets`` carries no
# ``HTTP_PRESETS`` registry yet (read 2026-09-12, only ``DOCUMENT_PRESETS``
# exists) - this import fails, failing every test below it in this block at
# collection.


def test_http_presets_parity_backend_and_frontend():
    from modules.autocount.presets import HTTP_PRESETS

    try:
        from modules.autocount.presets import HTTP_ENTITY_TYPES
    except ImportError:  # pragma: no cover - tolerate either export shape
        HTTP_ENTITY_TYPES = set(HTTP_PRESETS)

    src = TS_PATH.read_text()
    ts_http = _string_array(src, "AC_HTTP_ENTITY_TYPES")

    assert set(HTTP_PRESETS.keys()) == set(HTTP_ENTITY_TYPES)
    assert set(HTTP_PRESETS.keys()) == ts_http, (
        f"backend HTTP_PRESETS {sorted(HTTP_PRESETS)} != frontend "
        f"AC_HTTP_ENTITY_TYPES {sorted(ts_http)}"
    )
    # sprint-5/10 S5b (AC-10-40) - `stock_balance` joins the open REST API
    # preset set.
    # sprint-5/14 section 11 (AC-14-40) - `branch` joins as an HTTP-only master.
    # Plan 37 (ITEM-CLASS-SS) - `item_class` joins as an HTTP-only master.
    assert ts_http == {
        "product", "customer", "warehouse", "product_category", "brand", "unit_of_measure",
        "stock_balance", "branch", "item_class", "payment_term",
    }


def test_http_preset_canonical_fields_exist_on_their_entity_class():
    from modules.autocount.presets import HTTP_PRESETS

    for entity_type, preset in HTTP_PRESETS.items():
        profile = ENTITY_PROFILES[entity_type]
        declared = set(profile.record_model.model_fields)
        for row in preset.rows:
            assert row.canonical_field in declared, (
                f"{entity_type} preset row maps to '{row.canonical_field}', "
                f"not a field on {profile.record_model.__name__}"
            )
