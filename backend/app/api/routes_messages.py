from __future__ import annotations

import base64
import json
from datetime import datetime
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.routing import APIRoute
from sqlalchemy import select, tuple_
from sqlalchemy.orm import selectinload

from app.core.security import require_session
from app.db.models import Account, Folder, Message
from app.db.session import DBSession
from app.schemas.message import (
    AttachmentMeta,
    BatchSeenAction,
    FlagsUpdate,
    ForwardRequest,
    MessageBatchFailure,
    MessageBatchRequest,
    MessageBatchResult,
    MessageDetail,
    MessageListPage,
    MessageOut,
    ReplyRequest,
    SendResult,
    message_out,
)
from app.services import mailbox_messages
from app.services.errors import ServiceError
from app.services.mailbox_scope import envelope_matches, folder_scope


class MailboxRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def handle(request):
            try:
                return await handler(request)
            except ServiceError as exc:
                raise HTTPException(exc.status_code, exc.detail) from exc

        return handle


router = APIRouter(
    route_class=MailboxRoute,
    prefix="/api/messages",
    tags=["messages"],
    dependencies=[Depends(require_session)],
)


def _encode_cursor(date_sent: datetime | None, message_id: int) -> str:
    payload = json.dumps([date_sent.isoformat() if date_sent else None, message_id])
    return base64.urlsafe_b64encode(payload.encode()).decode()


def _decode_cursor(cursor: str) -> tuple[datetime | None, int]:
    date_str, message_id = json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
    return (datetime.fromisoformat(date_str) if date_str else None, message_id)


@router.get("", response_model=MessageListPage)
async def list_messages(
    db: DBSession,
    account_id: int | None = None,
    folder_id: int | None = None,
    unread_only: bool = False,
    notifications_only: bool = False,
    search: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=200),
    cursor: str | None = None,
    all_folders: bool = False,
) -> MessageListPage:
    query = (
        select(Message)
        .join(Folder, Message.folder_id == Folder.id)
        .join(Account, Message.account_id == Account.id)
        .options(selectinload(Message.account))
        .where(*folder_scope(account_id, folder_id, all_folders))
    )
    if notifications_only:
        query = query.where(
            Message.notification_eligible.is_(True),
            Message.folder.has(Folder.is_inbox.is_(True)),
        )
    if unread_only:
        query = query.where(Message.is_seen.is_(False))
    if search and (term := search.strip()):
        query = query.where(envelope_matches(term))

    query = query.order_by(Message.date_sent.desc(), Message.id.desc())
    page = query
    cursor_date = None
    if cursor:
        cursor_date, cursor_id = _decode_cursor(cursor)
        if cursor_date is None:
            page = query.where(Message.date_sent.is_(None), Message.id < cursor_id)
        else:
            # Seek directly into the date/id index. An OR for undated messages
            # here would make SQLite scan from the beginning of the folder.
            page = query.where(tuple_(Message.date_sent, Message.id) < (cursor_date, cursor_id))

    rows = list(await db.scalars(page.limit(limit + 1)))
    if cursor_date is not None and len(rows) <= limit:
        # Row comparisons exclude NULL dates, which sort last. Include the
        # lookahead row even if the dated portion exactly filled this page.
        undated = query.where(Message.date_sent.is_(None)).limit(limit + 1 - len(rows))
        rows.extend(await db.scalars(undated))

    has_more = len(rows) > limit
    rows = rows[:limit]

    items = [message_out(message) for message in rows]

    next_cursor = _encode_cursor(rows[-1].date_sent, rows[-1].id) if has_more and rows else None
    return MessageListPage(items=items, next_cursor=next_cursor)


@router.post("/mark-all-read")
async def mark_all_read(
    db: DBSession,
    account_id: int | None = None,
    folder_id: int | None = None,
    mailbox_revision: int | None = None,
) -> dict:
    if mailbox_revision is not None and account_id is None:
        raise HTTPException(422, "A mailbox revision requires an account.")
    return await mailbox_messages.mark_all_read(db, account_id, folder_id, mailbox_revision)


@router.post("/batch", response_model=MessageBatchResult)
async def batch_messages(payload: MessageBatchRequest, db: DBSession) -> MessageBatchResult:
    actions = {
        action.id: mailbox_messages.FlagChanges(seen=action.seen)
        if isinstance(action, BatchSeenAction)
        else None
        for action in payload.actions
    }
    errors = await mailbox_messages.apply_message_actions(db, payload.account_id, actions)
    return MessageBatchResult(
        succeeded=[mid for mid in actions if mid not in errors],
        failed=[MessageBatchFailure(id=mid, error=errors[mid]) for mid in actions if mid in errors],
    )


@router.get("/{message_id}", response_model=MessageDetail)
async def get_message(message_id: int, db: DBSession, mark_seen: bool = True) -> MessageDetail:
    message, parsed = await mailbox_messages.get_message(message_id, db, mark_seen)
    return MessageDetail(
        id=message.id,
        account_id=message.account_id,
        account_name=message.account.name,
        account_color=message.account.color,
        folder_id=message.folder_id,
        subject=parsed.get("subject"),
        from_name=parsed.get("from_name"),
        from_addr=parsed.get("from_addr"),
        reply_to=parsed.get("reply_to", []),
        to_addrs=json.loads(parsed.get("to_addrs") or "[]"),
        cc_addrs=json.loads(parsed.get("cc_addrs") or "[]"),
        date_sent=parsed.get("date_sent"),
        text_body=parsed.get("text_body"),
        html_body=parsed.get("html_body"),
        attachments=[AttachmentMeta(**a) for a in parsed.get("attachments", [])],
        message_id_header=parsed.get("message_id_header"),
        references=parsed.get("references"),
    )


@router.get("/{message_id}/attachments/{part_index}")
async def get_attachment(message_id: int, part_index: str, db: DBSession):
    payload, content_type, filename = await mailbox_messages.get_attachment(
        message_id, part_index, db
    )
    encoded = quote(filename or "attachment", safe="")
    headers = {
        "Content-Disposition": f"attachment; filename=\"attachment\"; filename*=UTF-8''{encoded}",
        "X-Content-Type-Options": "nosniff",
    }
    return Response(content=payload, media_type=content_type, headers=headers)


@router.post("/{message_id}/flags", response_model=MessageOut)
async def update_flags(message_id: int, payload: FlagsUpdate, db: DBSession) -> MessageOut:
    flags = mailbox_messages.FlagChanges(seen=payload.seen, flagged=payload.flagged)
    return message_out(await mailbox_messages.update_flags(message_id, flags, db))


@router.delete("/{message_id}")
async def delete_message(message_id: int, db: DBSession) -> dict:
    await mailbox_messages.delete_message(message_id, db)
    return {"deleted": True}


@router.post("/{message_id}/reply")
async def reply(message_id: int, payload: ReplyRequest, db: DBSession) -> SendResult:
    return await mailbox_messages.send_from_message(message_id, payload, db, reply=True)


@router.post("/{message_id}/forward")
async def forward(message_id: int, payload: ForwardRequest, db: DBSession) -> SendResult:
    return await mailbox_messages.send_from_message(message_id, payload, db, reply=False)
