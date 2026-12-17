import json
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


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
    reply_to: list[str] = Field(default_factory=list)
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


class BatchSeenAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int = Field(gt=0)
    seen: bool


class BatchDeleteAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int = Field(gt=0)
    delete: Literal[True]


class MessageBatchRequest(BaseModel):
    account_id: int = Field(gt=0)
    actions: list[BatchSeenAction | BatchDeleteAction] = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def distinct_ids(self):
        if len({action.id for action in self.actions}) != len(self.actions):
            raise ValueError("Message IDs must be distinct")
        return self


class MessageBatchFailure(BaseModel):
    id: int
    error: str


class MessageBatchResult(BaseModel):
    succeeded: list[int]
    failed: list[MessageBatchFailure]


class OutgoingMessageRequest(BaseModel):
    account_id: int | None = None
    mailbox_revision: int | None = Field(default=None, ge=0)
    to: list[str]
    cc: list[str] = []
    bcc: list[str] = []
    subject: str
    body_html: str


class ReplyRequest(OutgoingMessageRequest):
    pass


class ForwardRequest(OutgoingMessageRequest):
    pass


class SendResult(BaseModel):
    sent: bool = Field(
        description="The sending server accepted submission for at least one recipient."
    )
    warning: str | None = None
    rejected_recipients: list[str] = Field(default_factory=list)
