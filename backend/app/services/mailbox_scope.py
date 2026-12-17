"""Shared account, folder, and cached envelope predicates for mailbox lists."""

from sqlalchemy import or_

from app.db.models import Account, Folder, Message


def folder_scope(account_id: int | None, folder_id: int | None, all_folders: bool):
    conditions = [Account.is_active.is_(True)]
    if account_id is not None:
        conditions.append(Folder.account_id == account_id)
    if folder_id is not None:
        conditions.append(Folder.id == folder_id)
    elif not all_folders:
        conditions.append(Folder.is_inbox.is_(True))
    return conditions


def envelope_matches(search: str):
    escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped}%"
    return or_(
        Message.subject.ilike(pattern, escape="\\"),
        Message.from_name.ilike(pattern, escape="\\"),
        Message.from_addr.ilike(pattern, escape="\\"),
        Message.to_addrs.ilike(pattern, escape="\\"),
        Message.cc_addrs.ilike(pattern, escape="\\"),
    )
