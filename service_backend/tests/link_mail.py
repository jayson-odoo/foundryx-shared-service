"""Read a link token the way a user gets it: from the mail that was sent.

FOSS-27: neither the token tables nor the stored mail (``email_outbox``) keep
a link token, so tests take it from the mail as delivered. Without a mail
connection the delivery is ``OutboxEmailService._dev_deliver``; the autouse
fixture ``_record_dev_mail`` in ``conftest.py`` records each one here.
"""
import re

# (to_email, template_key, link) per delivered mail, oldest first.
DELIVERED: list = []


def _links(to_email: str, template_key: str) -> list:
    return [link for to, key, link in DELIVERED if to == to_email and key == template_key]


def _token(link: str, path: str):
    m = re.search(re.escape(path) + r"\?token=([A-Za-z0-9_\-]+)", link)
    return m.group(1) if m else None


def token_from_mail(db, to_email: str, template_key: str, path: str) -> str:
    """The ``?token=`` value of the newest ``template_key`` mail to ``to_email``."""
    links = _links(to_email, template_key)
    assert links, f"no {template_key} mail to {to_email}"
    token = _token(links[-1], path)
    assert token, f"no {path} link in the {template_key} mail"
    return token


def tokens_from_mails(db, to_email: str, template_key: str, path: str) -> list:
    """Every ``?token=`` value of ``template_key`` mails to ``to_email``, oldest first."""
    return [t for t in (_token(link, path) for link in _links(to_email, template_key)) if t]
