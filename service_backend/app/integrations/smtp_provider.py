"""Generic SMTP provider (plan 09 D4) - covers any SMTP endpoint (Gmail, SES,
Resend, Mailgun, self-hosted). One adapter, any provider; API-native adapters
(Resend REST / SES SDK) are BL-046.

`test()` without a target = connection check: connect + (when credentials are
set) authenticate, then QUIT - no mail sent. With a target = send a real test
email. `send()` is the dispatcher's transport.

A tenant's host is a tenant-set address: it must be a public address, checked
at save and at every connect (`url_guard.public_addresses`). The platform's
own row (the deployment default relay) may use any host.
"""
import ipaddress
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any, Dict, List, Optional

from app.config import settings
from app.integrations.base import FieldProblem, TestResult
from app.services.url_guard import UrlGuardError, public_addresses

_HOST_SUBJECT = "The SMTP host"


class _PublicHostOnly:
    """Connects only to an address that passes the egress guard. TLS still
    verifies the certificate against the host name (smtplib keeps it in
    ``_host``)."""

    def _get_socket(self, host, port, timeout):
        last: Optional[OSError] = None
        for address in public_addresses(host, port, subject=_HOST_SUBJECT):
            try:
                return super()._get_socket(address, port, timeout)
            except OSError as exc:
                last = exc
        raise last or OSError("No usable address.")


class _GuardedSMTP(_PublicHostOnly, smtplib.SMTP):
    pass


class _GuardedSMTPSSL(_PublicHostOnly, smtplib.SMTP_SSL):
    pass


def host_error(config: Dict[str, Any]) -> Optional[str]:
    """The save-time form of the connect-time rule, without a DNS lookup: an
    address literal or ``localhost`` that is private or reserved. A name that
    resolves to such an address is refused when it is used."""
    host = str((config or {}).get("host") or "").strip().lower()
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if host != "localhost":
            return None
    try:
        public_addresses(host, 0, subject=_HOST_SUBJECT)
    except UrlGuardError as exc:
        return FieldProblem("host", str(exc))
    except OSError:
        return None
    return None


def _smtp_connect(
    config: Dict[str, Any], credentials: Dict[str, Any], *, operator_owned: bool = False
) -> smtplib.SMTP:
    """Open + authenticate an SMTP session per the connection config."""
    host = str(config.get("host", ""))
    port = int(config.get("port", 587))
    security = str(config.get("security", "starttls"))
    timeout = settings.email_send_timeout_seconds
    plain_class = smtplib.SMTP if operator_owned else _GuardedSMTP
    ssl_class = smtplib.SMTP_SSL if operator_owned else _GuardedSMTPSSL

    if security == "ssl":
        client: smtplib.SMTP = ssl_class(
            host, port, timeout=timeout, context=ssl.create_default_context()
        )
    else:
        client = plain_class(host, port, timeout=timeout)
        if security == "starttls":
            client.starttls(context=ssl.create_default_context())

    username = str(config.get("username", ""))
    password = str(credentials.get("password", ""))
    if username and password:
        client.login(username, password)
    return client


def smtp_send(
    config: Dict[str, Any],
    credentials: Dict[str, Any],
    to_email: str,
    subject: str,
    html_body: str,
    text_body: str,
    *,
    operator_owned: bool = False,
) -> None:
    """Send one email over the connection. Raises on any transport failure."""
    msg = EmailMessage()
    from_email = str(config.get("fromEmail") or config.get("username", ""))
    from_name = str(config.get("fromName", ""))
    msg["From"] = formataddr((from_name, from_email)) if from_name else from_email
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")

    client = _smtp_connect(config, credentials, operator_owned=operator_owned)
    try:
        client.send_message(msg)
    finally:
        try:
            client.quit()
        except Exception:  # noqa: BLE001 - best-effort QUIT
            pass


class SmtpProvider:
    provider = "smtp"
    type = "email"
    title = "Email (SMTP)"
    description = (
        "Send invites, password resets and verifications from your own mail server. "
        "Works with any SMTP provider - Gmail, SES, Resend, Mailgun or self-hosted."
    )
    icon = "mail"
    test_label = "Send test email"
    # The test needs to know whether the platform owns the row (any host).
    test_needs_context = True
    test_target = {"label": "Send a test email to", "placeholder": "you@yourcompany.com"}

    def fields(self) -> List[Dict[str, Any]]:
        return [
            {"key": "host", "label": "SMTP host", "type": "text", "required": True,
             "placeholder": "smtp.yourcompany.com"},
            {"key": "port", "label": "Port", "type": "number", "required": True,
             "defaultValue": "587"},
            {"key": "security", "label": "Security", "type": "select", "required": True,
             "defaultValue": "starttls",
             "options": [
                 {"value": "starttls", "label": "STARTTLS"},
                 {"value": "ssl", "label": "SSL/TLS"},
                 {"value": "none", "label": "None (not recommended)"},
             ]},
            {"key": "username", "label": "Username", "type": "text", "required": False,
             "placeholder": "mailer@yourcompany.com"},
            {"key": "password", "label": "Password", "type": "password", "required": False,
             "secret": True},
            {"key": "fromEmail", "label": "From email", "type": "text", "required": True,
             "placeholder": "no-reply@yourcompany.com"},
            {"key": "fromName", "label": "From name", "type": "text", "required": False,
             "placeholder": "Your Company"},
        ]

    def validate_config(self, config: Dict[str, Any]) -> Optional[str]:
        return host_error(config)

    def validate_platform_config(self, config: Dict[str, Any]) -> Optional[str]:
        """Operator-owned row: any host (an internal relay included)."""
        return None

    def send(
        self,
        config: Dict[str, Any],
        credentials: Dict[str, Any],
        to_email: str,
        subject: str,
        html_body: str,
        text_body: str,
        *,
        operator_owned: bool = False,
    ) -> None:
        """Dispatcher transport - raises on failure (drives retry/fallback)."""
        smtp_send(
            config, credentials, to_email, subject, html_body, text_body,
            operator_owned=operator_owned,
        )

    def test(
        self,
        config: Dict[str, Any],
        credentials: Dict[str, Any],
        target: Optional[str] = None,
        db: Any = None,
        tenant_id: Optional[str] = None,
    ) -> TestResult:
        from app.models.tenant import PLATFORM_TENANT_ID

        operator_owned = tenant_id == PLATFORM_TENANT_ID
        try:
            if target:
                from app.services.email_templates import render_email

                subject, html, text = render_email(
                    "test", {"product": "Foundryx EMS"}
                )
                smtp_send(
                    config, credentials, target, subject, html, text,
                    operator_owned=operator_owned,
                )
                return TestResult(ok=True, message=f"Test email sent to {target}.")
            client = _smtp_connect(config, credentials, operator_owned=operator_owned)
            try:
                client.noop()
            finally:
                try:
                    client.quit()
                except Exception:  # noqa: BLE001
                    pass
            return TestResult(ok=True, message="Connection verified.")
        except UrlGuardError as e:
            return TestResult(ok=False, message=str(e))
        except smtplib.SMTPAuthenticationError as e:
            detail = e.smtp_error.decode() if isinstance(e.smtp_error, bytes) else str(e.smtp_error)
            return TestResult(ok=False, message=f"SMTP authentication failed ({e.smtp_code} {detail}).")
        except (smtplib.SMTPException, OSError) as e:
            host = config.get("host", "?")
            port = config.get("port", "?")
            return TestResult(ok=False, message=f"Could not connect to {host}:{port} ({e}).")
