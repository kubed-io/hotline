"""The members' directory: who is here, under which name, and for how long (MBR-1,
MBR-2, MBR-15 to MBR-17, MBR-20 to MBR-22, MAIL-15).

Two rules keep a name to one key under a race, whatever the store:

- **A claiming key's record is written before it claims.** A claim whose holder has
  no record is taken over, so a claim by a key with no record yet could be taken by
  a racing joiner, and one name would have two keys.
- **A candidate that loses its claim deletes its record**, and a join that finds the
  name held by a live member never makes a candidate at all.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from kubed.mcp.store import StoreConflict

from ..backends import BackendRegistry
from ..config import MembersSettings
from ..domain import (
    Heartbeat,
    InvalidRequest,
    Joined,
    MemberForbidden,
    MemberNotFound,
    MemberRecord,
    NameTaken,
    Registration,
    hash_token,
    new_id,
    new_token,
    slug_of,
    token_matches,
    utc_now,
)
from ..domain.members import NAME_MAX
from .member_records import MemberRecords

# A name or an id can be lost to a racer more than once before the holder's record
# is the one to update; each pass sees the winner, so this is never reached.
ATTEMPTS = 8

SLICES = 8  # a member key is 32 hex digits: eight slices of four


@dataclass(frozen=True)
class Member:
    record: MemberRecord
    online: bool


def _joined_of(record: MemberRecord, token: str) -> Joined:
    return Joined(
        member_key=record.member_key,
        member_token=token,
        address=f"{record.namespace}/{record.name}",
    )


class Members:
    def __init__(
        self,
        records: MemberRecords,
        settings: MembersSettings,
        backends: BackendRegistry,
    ) -> None:
        self._records = records
        self._settings = settings
        self._backends = backends

    # -- register and join --------------------------------------------------

    async def register(self, reg: Registration) -> Joined:
        """A join without a ``member_id``, a session registering itself with one."""
        if reg.member_id is None:
            return await self._join(reg)
        return await self._register_session(reg)

    def _configured(self, namespace: str, name: str) -> bool:
        return any(
            a.namespace == namespace and a.name == name for a in self._backends.agents
        )

    async def _begin(self, record: MemberRecord, ttl: int) -> None:
        """Where a presence starts: #16's wake and ``lapse:`` timer hang here
        (MAIL-7, MAIL-16). The record is written, so a visible presence has one."""
        await self._records.set_presence(record.member_key, ttl)
        await self._records.refresh(record)

    async def _join(self, reg: Registration) -> Joined:
        namespace, name = reg.namespace, reg.name
        assert name is not None  # a join's name is required by Registration
        if self._configured(namespace, name):
            raise NameTaken("that name belongs to a configured agent")
        token = new_token()
        token_hash = hash_token(token)
        conflict: StoreConflict | None = None
        for _ in range(ATTEMPTS):
            try:
                got = await self._join_once(reg, token, token_hash)
            except StoreConflict as lost:
                conflict = lost  # many joiners of one name: the next pass sees fewer
                continue
            if got is not None:
                return got
        raise conflict or NameTaken("that name is busy; try again")

    async def _join_once(
        self, reg: Registration, token: str, token_hash: str
    ) -> Joined | None:
        namespace, name = reg.namespace, reg.name
        assert name is not None

        def replace(old: MemberRecord) -> MemberRecord:
            # The holder's key stays (mail waiting for it stays reachable, MAIL-6);
            # its labels are replaced, its binding is the replaced session's.
            return old.model_copy(
                update={
                    "harness": reg.harness,
                    "member_id": None,
                    "joined": True,
                    "left": False,
                    "title": reg.title,
                    "status": reg.status,
                    "labels": reg.labels,
                    "token_hash": token_hash,
                }
            )

        holder_key = await self._records.key_of(namespace, name)
        holder = None if holder_key is None else await self._records.get(holder_key)
        if holder is not None:
            # A live holder: no candidate is made, so nothing is left behind.
            updated = await self._records.update(holder.member_key, replace)
            if updated is None:
                return None  # it expired under us
            if holder.member_id is not None:
                await self._records.release_member_id(
                    holder.member_id, holder.member_key
                )
            await self._begin(updated, self._settings.join_ttl)
            return _joined_of(updated, token)
        key = new_id("mbr")
        now = utc_now()
        candidate = MemberRecord(
            member_key=key,
            namespace=namespace,
            name=name,
            harness=reg.harness,
            joined=True,
            title=reg.title,
            status=reg.status,
            labels=reg.labels,
            token_hash=token_hash,
            created_at=now,
            updated_at=now,
        )
        await self._records.write(candidate)  # before the claim
        if await self._records.claim_name(namespace, name, key) == key:
            await self._begin(candidate, self._settings.join_ttl)
            return _joined_of(candidate, token)
        # Lost the race: the winner's record is live (it was written first).
        await self._records.discard(key)
        return None

    def _derived(self, reg: Registration, key: str) -> Iterator[str]:
        """Names for a session with no alias: from its title, else
        ``<harness>-<namespace>``; a taken one gets the next four hex digits of the
        key appended."""
        base = slug_of(reg.title)
        parts = [key[4 + 4 * i : 8 + 4 * i] for i in range(SLICES)]
        if base:
            yield base
        else:
            base = f"{reg.harness}-{reg.namespace}"
        for part in parts:
            base = f"{base[: NAME_MAX - 5].rstrip('-')}-{part}"
            yield base

    async def _register_session(self, reg: Registration) -> Joined:
        member_id = reg.member_id
        assert member_id is not None and reg.harness is not None
        namespace = reg.namespace
        token = new_token()
        token_hash = hash_token(token)
        conflict: StoreConflict | None = None
        for _ in range(ATTEMPTS):
            held = await self._records.key_of_member_id(member_id)
            old = None if held is None else await self._records.get(held)
            fresh = old is None
            key = new_id("mbr") if old is None else old.member_key
            if reg.alias is not None:
                names: Iterator[str] = iter([reg.alias])
            elif old is not None and old.namespace == namespace:
                names = _chain([old.name], self._derived(reg, key))
            else:
                names = self._derived(reg, key)
            names = iter(names)
            if fresh:
                now = utc_now()
                first = next(names)
                names = _chain([first], names)
                candidate = MemberRecord(
                    member_key=key,
                    namespace=namespace,
                    name=first,  # tentative: set for good once the claim is won
                    member_id=member_id,
                    harness=reg.harness,
                    title=reg.title,
                    status=reg.status,
                    labels=reg.labels,
                    token_hash=token_hash,
                    created_at=now,
                    updated_at=now,
                )
                await self._records.write(candidate)  # before any claim
                if await self._records.claim_member_id(member_id, key) != key:
                    # Another registration of this session won: join its record.
                    await self._records.discard(key)
                    continue
            won = None
            for name in names:
                if self._configured(namespace, name):
                    if reg.alias is not None:
                        await self._abandon(fresh, key, member_id)
                        raise NameTaken("that name belongs to a configured agent")
                    continue
                if await self._records.claim_name(namespace, name, key) == key:
                    won = name
                    break
                if reg.alias is not None:
                    await self._abandon(fresh, key, member_id)
                    raise NameTaken("that name is taken")
            if won is None:
                await self._abandon(fresh, key, member_id)
                raise NameTaken("no free name; give an alias")
            previous = None if old is None else (old.namespace, old.name)

            def replace(rec: MemberRecord, won: str = won) -> MemberRecord:
                return rec.model_copy(
                    update={
                        "name": won,
                        "namespace": namespace,
                        "harness": reg.harness,
                        "joined": False,
                        "left": False,
                        "title": reg.title,
                        "status": reg.status,
                        "labels": reg.labels,
                        "token_hash": token_hash,
                    }
                )

            try:
                updated = await self._records.update(key, replace)
            except StoreConflict as lost:
                conflict = lost
                continue
            if updated is None:
                continue  # the record expired under us
            if previous is not None and previous != (namespace, won):
                await self._records.release_name(*previous, key)
            await self._begin(updated, self._settings.ttl)
            return _joined_of(updated, token)
        raise conflict or NameTaken("that session is busy; try again")

    async def _abandon(self, fresh: bool, key: str, member_id: str) -> None:
        """A registration that gets no name leaves nothing a retry can't use."""
        if fresh:
            await self._records.release_member_id(member_id, key)
            await self._records.discard(key)

    # -- heartbeat, bind, leave ---------------------------------------------

    async def _authorised(self, key: str, token: str | None) -> MemberRecord:
        record = await self._records.get(key)
        if record is None:
            raise MemberNotFound("no such member")
        if not token_matches(record, token):
            raise MemberForbidden("the member token is missing, wrong or superseded")
        return record

    async def heartbeat(self, key: str, token: str | None, change: Heartbeat) -> None:
        """Refreshes the presence (it revives a lapsed one while the record lives),
        and changes the title, status or binding given. An expired record is not
        found: nothing here writes one back."""
        record = await self._authorised(key, token)
        if record.left:
            raise MemberForbidden("the member has left")
        bound = change.member_id
        if bound is not None:
            if not record.joined:
                if bound != record.member_id:
                    raise InvalidRequest("a registered member's member_id is its own")
                bound = None
            elif await self._records.claim_member_id(bound, key) != key:
                raise NameTaken("that member_id is bound to another member")

        def apply(old: MemberRecord) -> MemberRecord | None:
            fields: dict[str, object] = {}
            if change.title is not None:
                fields["title"] = change.title
            if change.status is not None:
                fields["status"] = change.status
            if bound is not None:
                fields["member_id"] = bound
            return old.model_copy(update=fields)

        updated = await self._records.update(key, apply)
        if updated is None:
            if bound is not None:
                await self._records.release_member_id(bound, key)
            raise MemberNotFound("no such member")
        if bound is not None and record.member_id not in (None, bound):
            await self._records.release_member_id(record.member_id, key)
        await self._records.set_presence(key, self._settings.ttl)
        await self._records.refresh(updated)

    async def leave(self, key: str, token: str | None) -> None:
        """Ends the presence and marks the record ``left``; a second leave changes
        nothing. The token stays good for this alone."""
        record = await self._authorised(key, token)
        if record.left:
            return
        # Where a presence ends: #16's wake and ``lapse:`` timer hang here
        # (MAIL-7, MAIL-16).
        updated = await self._records.update(
            key, lambda old: old.model_copy(update={"left": True})
        )
        await self._records.drop_presence(key)
        if updated is not None:
            await self._records.refresh(updated)

    # -- read ---------------------------------------------------------------

    async def find(self, namespace: str, name: str) -> Member | None:
        key = await self._records.key_of(namespace, name)
        if key is None:
            return None
        record = await self._records.get(key)
        if record is None:
            return None
        (online,) = await self._records.present([key])
        return Member(record, online)

    async def roster(self) -> list[Member]:
        """Every member whose record lives, newest first."""
        keys = await self._records.listing()
        found = await self._records.get_many(keys)
        live = [r for r in found if r is not None]
        present = await self._records.present([r.member_key for r in live])
        return [Member(r, p) for r, p in zip(live, present, strict=True)]


def _chain(first: list[str], rest: Iterator[str]) -> Iterator[str]:
    yield from first
    yield from rest
