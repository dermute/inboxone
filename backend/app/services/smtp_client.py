from email.message import EmailMessage

import aiosmtplib
from aiosmtplib.errors import SMTPRecipientsRefused


async def send_basic_auth(
    message: EmailMessage,
    *,
    host: str,
    port: int,
    use_tls: bool,
    username: str,
    password: str,
) -> tuple[bool, list[str]]:
    try:
        rejected, _ = await aiosmtplib.send(
            message,
            hostname=host,
            port=port,
            username=username,
            password=password,
            use_tls=use_tls if port == 465 else False,
            start_tls=use_tls if port != 465 else False,
        )
    except SMTPRecipientsRefused as exc:
        return False, list(dict.fromkeys(error.recipient for error in exc.recipients))
    return True, list(rejected)


async def test_smtp_connection(
    *, host: str, port: int, use_tls: bool, username: str, password: str
) -> None:
    client = aiosmtplib.SMTP(
        hostname=host,
        port=port,
        use_tls=use_tls if port == 465 else False,
        start_tls=use_tls if port != 465 else False,
    )
    await client.connect()
    try:
        await client.login(username, password)
    finally:
        await client.quit()
