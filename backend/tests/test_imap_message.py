from unittest.mock import Mock

import pytest
from imapclient import IMAPClient
from imapclient.exceptions import IMAPClientAbortError, IMAPClientError
from imapclient.response_types import BodyData

from app.services import imap_message, mail_parser


@pytest.fixture
def multipart_message():
    header = (
        b"Subject: Synthetic message\r\nFrom: sender@example.test\r\n"
        b"Reply-To: reply@example.test\r\nMessage-ID: <message@example.test>\r\n"
        b"References: <original@example.test>\r\n"
        b'Content-Type: multipart/mixed; boundary="mixed"\r\n\r\n'
    )
    alternative = b'Content-Type: multipart/alternative; boundary="alt"\r\n\r\n'
    related = b'Content-Type: multipart/related; boundary="rel"; start="<body>"\r\n\r\n'
    image = (
        b"Content-Type: image/png\r\nContent-Transfer-Encoding: base64\r\n"
        b'Content-Disposition: inline; filename="image.png"\r\nContent-ID: <image>\r\n\r\n'
    )
    html = (
        b"Content-Type: text/html; charset=iso-8859-1\r\n"
        b"Content-Transfer-Encoding: quoted-printable\r\nContent-ID: <body>\r\n\r\n"
    )
    attachment = (
        b"Content-Type: application/pdf\r\nContent-Transfer-Encoding: base64\r\n"
        b"Content-Disposition: attachment; filename*=utf-8''%E8%AB%8B%E6%B1%82%E6%9B%B8.pdf\r\n"
        b"Content-ID: <pdf>\r\n\r\n"
    )
    unnamed = b"Content-Type: application/octet-stream\r\nContent-Disposition: attachment\r\n\r\n"
    plain_body, html_body = b"Headerless plain", b"<p>Caf=E9</p>"
    raw = (
        header
        + b"--mixed\r\n"
        + alternative
        + b"--alt\r\n\r\n"
        + plain_body
        + b"\r\n--alt\r\n"
        + related
        + b"--rel\r\n"
        + image
        + b"aW1hZ2U="
        + b"\r\n--rel\r\n"
        + html
        + html_body
        + b"\r\n--rel--\r\n--alt--\r\n--mixed\r\n"
        + attachment
        + b"cGRm"
        + b"\r\n--mixed\r\n"
        + unnamed
        + b"unnamed bytes\r\n--mixed--\r\n"
    )
    body_structure = BodyData.create(
        (
            (
                (b"TEXT", b"PLAIN", None, None, None, b"7BIT", len(plain_body), 1),
                (
                    (b"IMAGE", b"PNG", None, b"<image>", None, b"BASE64", 8),
                    (
                        b"TEXT",
                        b"HTML",
                        None,
                        b"<body>",
                        None,
                        b"QUOTED-PRINTABLE",
                        len(html_body),
                        1,
                    ),
                    b"RELATED",
                ),
                b"ALTERNATIVE",
            ),
            (b"APPLICATION", b"PDF", None, b"<pdf>", None, b"BASE64", 4),
            (b"APPLICATION", b"OCTET-STREAM", None, None, None, b"7BIT", len(b"unnamed bytes")),
            b"MIXED",
        )
    )
    return {
        b"BODY[]": raw,
        b"BODYSTRUCTURE": body_structure,
        b"BODY[HEADER]": header,
        b"BODY[1.MIME]": alternative,
        b"BODY[1.1.MIME]": b"\r\n",
        b"BODY[1.1]": plain_body,
        b"BODY[1.2.MIME]": related,
        b"BODY[1.2.1.MIME]": image,
        b"BODY[1.2.2.MIME]": html,
        b"BODY[1.2.2]": html_body,
        b"BODY[2.MIME]": attachment,
        b"BODY[3.MIME]": unnamed,
    }


def make_client(message, reject=None):
    client = Mock(spec=IMAPClient)

    def fetch(uids, items):
        assert uids == [41]
        if reject and reject[0] in items:
            raise reject[1]
        keys = (item.replace(".PEEK", "").encode("ascii") for item in items)
        return {41: {key: message[key] for key in keys if key in message}}

    client.fetch.side_effect = fetch
    return client


@pytest.mark.parametrize("mark_seen", [False, True])
def test_selective_message_keeps_mime_selection_and_attachment_indices(
    multipart_message, mark_seen
):
    client = make_client(multipart_message)
    detail = imap_message.fetch_for_display(client, "INBOX", 41, mark_seen, selective=True)
    expected = mail_parser.parse_full_message(multipart_message[b"BODY[]"])
    assert detail["text_body"] == "Headerless plain"
    assert detail["html_body"] == "<p>Café</p>"
    assert detail["attachments"] == [
        {
            "part_index": "3",
            "filename": "請求書.pdf",
            "content_type": "application/pdf",
            "content_id": "<pdf>",
            "size": None,
        },
        {
            "part_index": "4",
            "filename": None,
            "content_type": "application/octet-stream",
            "content_id": None,
            "size": 13,
        },
    ]
    expected["attachments"][0]["size"] = None
    assert detail == expected
    assert mail_parser.extract_attachment_bytes(multipart_message[b"BODY[]"], "3") == (
        b"pdf",
        "application/pdf",
        "請求書.pdf",
    )

    assert client.fetch.call_count == 3
    assert client.fetch.call_args.args[1] == ["BODY.PEEK[1.1]", "BODY.PEEK[1.2.2]"]
    assert client.add_flags.call_count == int(mark_seen)
    if mark_seen:
        client.add_flags.assert_called_once_with([41], [b"\\Seen"])


@pytest.mark.parametrize(
    "item, replacement",
    [(b"BODYSTRUCTURE", None), (b"BODY[2.MIME]", None), (b"BODY[1.1]", b"truncated")],
)
def test_incomplete_parts_fall_back_to_full_message(multipart_message, item, replacement):
    multipart_message[item] = replacement
    client = make_client(multipart_message)
    result = imap_message.fetch_for_display(client, "Archive", 41, False, selective=True)
    assert result == multipart_message[b"BODY[]"]
    assert client.fetch.call_args.args[1] == ["BODY.PEEK[]"]
    client.add_flags.assert_not_called()


def test_provider_rejection_falls_back_to_full_message_and_marks_seen(multipart_message):
    client = make_client(multipart_message, ("BODYSTRUCTURE", IMAPClientError("Unsupported")))
    result = imap_message.fetch_for_display(client, "Archive", 41, True, selective=True)
    assert result == multipart_message[b"BODY[]"]
    assert client.fetch.call_args.args[1] == ["BODY[]"]
    client.add_flags.assert_not_called()


def test_disconnect_propagates_without_retrying_on_the_same_socket(multipart_message):
    client = make_client(multipart_message, ("BODYSTRUCTURE", IMAPClientAbortError("Disconnected")))
    with pytest.raises(IMAPClientAbortError):
        imap_message.fetch_for_display(client, "Archive", 41, False, selective=True)
    assert client.fetch.call_count == 1
