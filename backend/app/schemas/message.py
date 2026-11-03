import json
from datetime import datetime

from pydantic import BaseModel


class MessageOut(BaseModel):
    id: int
    account_id: int
    account_color: str
    account_name: str
    folder_id: int
    subject: str | None
    from_name: str | None
    from_addr: str | None
    to_addrs: list[str] = []
    cc_addrs: list[str] = []
    date_sent: datetime | None
    is_seen: bool
    is_flagged: bool
    is_answered: bool
    has_attachments: bool
    snippet: str | None

    model_config = {"from_attributes": True}


class MessageListPage(BaseModel):
    items: list[MessageOut]
    next_cursor: str | None = None
    query_status: str = "complete"
    folders_checked: int = 0
    folders_total: int = 0
    errors: list[dict] = []


def message_out(message) -> MessageOut:
    return MessageOut(
        **{
            key: value
            for key, value in message.__dict__.items()
            if key in MessageOut.model_fields and key not in ("to_addrs", "cc_addrs")
        },
        account_color=message.account.color,
        account_name=message.account.name,
        to_addrs=json.loads(message.to_addrs or "[]"),
        cc_addrs=json.loads(message.cc_addrs or "[]"),
    )


class AttachmentMeta(BaseModel):
    part_index: str
    filename: str | None
    content_type: str
    size: int | None
    content_id: str | None = None


class MessageDetail(BaseModel):
    id: int
    account_id: int
    account_name: str
    account_color: str
    folder_id: int
    subject: str | None
    from_name: str | None
    from_addr: str | None
    to_addrs: list[str] = []
    cc_addrs: list[str] = []
    date_sent: datetime | None
    text_body: str | None
    html_body: str | None
    attachments: list[AttachmentMeta] = []
    message_id_header: str | None
    references: str | None


class FlagsUpdate(BaseModel):
    seen: bool | None = None
    flagged: bool | None = None


class OutgoingMessageRequest(BaseModel):
    account_id: int | None = None
    to: list[str]
    cc: list[str] = []
    bcc: list[str] = []
    subject: str
    body_html: str


class ReplyRequest(OutgoingMessageRequest):
    pass


class ForwardRequest(OutgoingMessageRequest):
    pass
