"""Read a link token the way a user gets it: from the mail that was sent.

FOSS-27: the database stores only the hash of a link token, so tests can no
longer read ``row.token`` back; they take it from the outbox mail body.
"""
import re

from app.models.email_outbox import EmailOutbox


def token_from_mail(db, to_email: str, template_key: str, path: str) -> str:
    """The ``?token=`` value of the newest ``template_key`` mail to ``to_email``."""
    row = (
        db.query(EmailOutbox)
        .filter(EmailOutbox.to_email == to_email, EmailOutbox.template_key == template_key)
        .order_by(EmailOutbox.created_at.desc(), EmailOutbox.id.desc())
        .first()
    )
    assert row is not None, f"no {template_key} mail to {to_email}"
    m = re.search(re.escape(path) + r"\?token=([A-Za-z0-9_\-]+)", row.html_body)
    assert m, f"no {path} link in the {template_key} mail"
    return m.group(1)


def tokens_from_mails(db, to_email: str, template_key: str, path: str) -> list:
    """Every ``?token=`` value of ``template_key`` mails to ``to_email``, oldest first."""
    rows = (
        db.query(EmailOutbox)
        .filter(EmailOutbox.to_email == to_email, EmailOutbox.template_key == template_key)
        .order_by(EmailOutbox.created_at.asc(), EmailOutbox.id.asc())
        .all()
    )
    out = []
    for r in rows:
        m = re.search(re.escape(path) + r"\?token=([A-Za-z0-9_\-]+)", r.html_body)
        if m:
            out.append(m.group(1))
    return out
