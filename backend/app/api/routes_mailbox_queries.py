from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.security import require_session
from app.db.models import Account, Folder, Message
from app.db.session import DBSession
from app.schemas.message import MessageListPage, message_out
from app.services import mailbox_queries

router = APIRouter(
    prefix="/api/mailbox-queries", tags=["messages"], dependencies=[Depends(require_session)]
)


@router.post("")
async def create_query(spec: mailbox_queries.QuerySpec, db: DBSession, request: Request) -> dict:
    if spec.folder_id is not None:
        folder = await db.get(Folder, spec.folder_id)
        if folder is None:
            raise HTTPException(404, "Folder not found")
        if spec.account_id is not None and spec.account_id != folder.account_id:
            raise HTTPException(400, "Folder does not belong to account")
    query = await mailbox_queries.create(db, spec)
    if await request.is_disconnected():
        mailbox_queries.cancel(query.id)
    return {"id": query.id}


@router.get("/{query_id}", response_model=MessageListPage)
async def query_page(query_id: str, db: DBSession, page: int = Query(default=0, ge=0)):
    query = mailbox_queries.get(query_id)
    if query is None:
        raise HTTPException(410, "These results have expired. Refresh to search again.")
    if page > len(query.pages):
        raise HTTPException(400, "Request the next page in order")
    mailbox_queries.request_page(query, page)
    ready = page < len(query.pages)
    ids = query.pages[page] if ready else []
    messages = (
        (
            await db.scalars(
                select(Message)
                .options(selectinload(Message.account))
                .where(Message.id.in_(ids), Message.account.has(Account.is_active.is_(True)))
            )
        ).all()
        if ids
        else []
    )
    if mailbox_queries.get(query_id) is not query:
        raise HTTPException(410, "These results have expired. Refresh to search again.")
    by_id = {message.id: message for message in messages}
    return MessageListPage(
        items=[message_out(by_id[mid]) for mid in ids if mid in by_id],
        next_cursor=str(page + 1) if ready and query.more[page] else None,
        query_status="pending" if not ready else "partial" if query.errors else "complete",
        folders_checked=query.checked,
        folders_total=len(query.sources),
        errors=query.errors,
    )


@router.delete("/{query_id}")
async def cancel_query(query_id: str):
    mailbox_queries.cancel(query_id)
    return {"cancelled": True}
