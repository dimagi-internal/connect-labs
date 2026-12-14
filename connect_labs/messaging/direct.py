"""Messaging someone directly: a PersonalID user who agreed, on no opportunity of the program.

PersonalID needs only a username to open a channel. The rule that a program messages its own
Connect Workers is labs' (`router/rules.py`), and it stays the default. A person who holds the
program adds someone here, by PersonalID username or by phone number, saying how they agreed;
the program's playbooks may then be started with them, by a person, like with anyone else. A demo
of a coach therefore needs no opportunity, no invite and no acceptance.

Adding sends nothing. Removing also closes their open conversations, so it means "stop".
"""

from __future__ import annotations

import re

from django.db import IntegrityError, transaction

from connect_labs.audit_trail.service import record as audit_record
from connect_labs.messaging import service
from connect_labs.messaging.models import DirectRecipient, Thread, ThreadState
from connect_labs.messaging.service import MessagingError
from connect_labs.workers.models import ConnectWorker, WorkerMembership

_USERNAME = re.compile(r"^[A-Za-z0-9._@+-]{3,150}$")
_PHONE = re.compile(r"^\+\d{7,15}$")


def recipient(worker: ConnectWorker, program_id) -> DirectRecipient | None:
    if program_id is None:
        return None
    return DirectRecipient.objects.filter(worker=worker, program_id=program_id).first()


def for_program(program_id) -> list[DirectRecipient]:
    return list(
        DirectRecipient.objects.filter(program_id=program_id, worker__erased_at__isnull=True).select_related("worker")
    )


def describe(row: DirectRecipient) -> dict:
    return {
        "username": row.worker.username,
        "name": row.name,
        "agreed": row.agreed,
        "added_by": row.added_by,
        "added_at": row.added_at.isoformat(),
    }


def _user_for(caller, program_id):
    from connect_labs.messaging import access

    reason = access.may_use_program(caller, program_id)
    if reason:
        raise MessagingError("forbidden", reason)
    return access.caller_for(caller).user


def listing(caller, program_id) -> list[DirectRecipient]:
    _user_for(caller, program_id)
    return for_program(program_id)


def _username_from_phone(phone: str) -> str:
    from connect_labs.messaging.transport import TransportError
    from connect_labs.messaging.transport.personalid import NotConfigured, username_for_phone

    number = re.sub(r"[\s().-]", "", phone)
    if not _PHONE.match(number):
        raise MessagingError("invalid", "Write the phone number with its country code, e.g. +221 77 123 45 67.")
    try:
        username = username_for_phone(number)
    except NotConfigured:
        raise MessagingError(
            "lookup_off",
            "Labs cannot look up phone numbers yet (Labs Admin › PersonalID messaging › Phone lookup). "
            "Use their PersonalID username instead.",
        ) from None
    except TransportError:
        raise MessagingError("lookup_failed", "PersonalID could not look that number up. Try again.") from None
    if username is None:
        raise MessagingError(
            "not_found", "No PersonalID account has that number. They need to sign up in the Connect app first."
        )
    return username


def add(caller, program_id, *, name: str, agreed: str, username: str = "", phone: str = "") -> DirectRecipient:
    """Let `program_id` message this person directly. Sends nothing. Adding them again updates the row."""
    user = _user_for(caller, program_id)
    username, phone = (username or "").strip(), (phone or "").strip()
    name, agreed = " ".join((name or "").split())[:255], " ".join((agreed or "").split())[:300]
    if bool(username) == bool(phone):
        raise MessagingError("invalid", "Give their PersonalID username or their phone number, one of the two.")
    if not name:
        raise MessagingError("invalid", "Give their name: it is how the opening greets them.")
    if not agreed:
        raise MessagingError("invalid", "Say how they agreed to be messaged, e.g. asked for it by email on 11 Dec.")
    if phone:
        username = _username_from_phone(phone)
    elif not _USERNAME.match(username):
        raise MessagingError("invalid", "That is not a PersonalID username.")
    worker = ConnectWorker.objects.filter(username__iexact=username).first()
    if worker is None:
        try:
            with transaction.atomic():
                worker = ConnectWorker.objects.create(username=username, name=name)
        except IntegrityError:  # the worker sync made them a moment ago
            worker = ConnectWorker.objects.get(username=username)
    if worker.erased_at is not None:
        raise MessagingError("invalid", "Their record was erased at their request, so labs does not message them.")
    if WorkerMembership.objects.filter(worker=worker, program_id=program_id).exists():
        raise MessagingError(
            "invalid", f"{worker.username} is already a Connect Worker in this program: message them as usual."
        )
    row, created = DirectRecipient.objects.update_or_create(
        worker=worker, program_id=program_id, defaults={"name": name, "agreed": agreed, "added_by": user.username}
    )
    audit_record(
        "create" if created else "update",
        resource_type="messaging_direct_recipient",
        resource_id=row.pk,
        program_id=program_id,
        metadata={"username": worker.username, "by": "phone" if phone else "username"},
        user=user,
    )
    return row


def remove(caller, program_id, username: str) -> int:
    """Stop messaging this person directly. Closes their open conversations here; returns how many."""
    user = _user_for(caller, program_id)
    row = (
        DirectRecipient.objects.filter(program_id=program_id, worker__username__iexact=(username or "").strip())
        .select_related("worker")
        .first()
    )
    if row is None:
        raise MessagingError("not_found", f"{username} is not messaged directly in this program.")
    worker, pk = row.worker, row.pk
    row.delete()
    closed = 0
    # Someone who has since joined an opportunity here keeps their conversations as a Connect Worker.
    if not WorkerMembership.objects.filter(worker=worker, program_id=program_id).exists():
        for thread in Thread.objects.filter(worker=worker, program_id=program_id, state=ThreadState.OPEN):
            service.close_thread(thread, "no longer messaged directly", by=user.username)
            closed += 1
    audit_record(
        "delete",
        resource_type="messaging_direct_recipient",
        resource_id=pk,
        program_id=program_id,
        metadata={"username": worker.username, "closed_threads": closed},
        user=user,
    )
    return closed
