"""Members in kubed-mcp's ``Store``: records, name and id claims, presence and the
roster (MBR-1, MBR-2). The only module that builds a member key or reads a member
TTL.
"""

from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from kubed.mcp.store import Store

from ..config import MembersSettings
from ..domain import MemberRecord, WakeRecord, tenant_key, utc_now

# How many keys the roster keeps (MBR-2).
MEMBER_INDEX_MAX = 1000

log = logging.getLogger(__name__)


def member_key_of(tenant: str, key: str) -> str:
    return tenant_key(tenant, f"member:{key}")


def presence_key(tenant: str, key: str) -> str:
    return tenant_key(tenant, f"presence:{key}")


def name_key(tenant: str, namespace: str, name: str) -> str:
    return tenant_key(tenant, f"name:{namespace}/{name}")


def member_id_key(tenant: str, member_id: str) -> str:
    return tenant_key(tenant, f"mid:{member_id}")


def grant_key(tenant: str, grant: str) -> str:
    """A one-use read address's entry (MCP-36), by the grant's SHA-256: the grant
    itself is never stored."""
    digest = hashlib.sha256(grant.encode()).hexdigest()
    return tenant_key(tenant, "grant:" + digest)


def member_index_key(tenant: str) -> str:
    """The tenant's roster."""
    return tenant_key(tenant, "idx:members")


def wake_key(tenant: str, member_key: str) -> str:
    """A box's wake record."""
    return tenant_key(tenant, f"wake:{member_key}")


def wake_index_key(tenant: str) -> str:
    """The tenant's boxes that have been given a wake record."""
    return tenant_key(tenant, "idx:wakes")


# A box's cap: a send keeps at most this many messages, so a peek of this many reads
# a whole box, which is how ``Mail.message`` finds one by its id.
BOX_MAX = 10_000


def box_name(tenant: str, member_key: str) -> str:
    """The Inbox box of a member: the store adds its own ``inbox:`` prefix."""
    return tenant_key(tenant, member_key)


def next_reader(key: str) -> str:
    """The reader ``a2a://inbox/_next`` takes as (MCP-32): apart from ``key``, the
    hooks' and the member routes' reader, so a ``_next`` read acks only what it gave."""
    return f"{key}:next"


def _age(at: Any, now: datetime) -> float:
    """Seconds since a presence's ``at``; one that doesn't parse is as old as can be,
    so a renewal writes it over."""
    try:
        return (now - datetime.fromisoformat(at)).total_seconds()
    except (TypeError, ValueError):
        return math.inf


def _ours(tenant: str, value: Any) -> MemberRecord | None:
    """The record ``value`` holds when it is ``tenant``'s, else None: a key built
    for one tenant never holds another's, so a mismatch is a key bug, and reads as
    missing. The warning names no value."""
    record = MemberRecord.model_validate(value)
    if record.tenant != tenant:
        log.warning("a member record's tenant differs from its key's; read as missing")
        return None
    return record


def _wake_ours(tenant: str, value: Any) -> WakeRecord | None:
    """``_ours`` for a wake record."""
    record = WakeRecord.model_validate(value)
    if record.tenant != tenant:
        log.warning("a wake record's tenant differs from its key's; read as missing")
        return None
    return record


class MemberRecords:
    """Every write is a ``Store.update``. No method lists keys."""

    def __init__(self, store: Store, settings: MembersSettings) -> None:
        self._store = store
        self._settings = settings

    @property
    def _record_ttl(self) -> int:
        return self._settings.record_ttl

    async def get(self, tenant: str, key: str) -> MemberRecord | None:
        value = await self._store.get(member_key_of(tenant, key))
        return None if value is None else _ours(tenant, value)

    async def get_many(self, tenant: str, keys: list[str]) -> list[MemberRecord | None]:
        found = await self._store.get_many(member_key_of(tenant, k) for k in keys)
        return [None if v is None else _ours(tenant, v) for v in found]

    async def write(self, record: MemberRecord) -> MemberRecord:
        """Creates or replaces ``member:<key>`` under the record's tenant."""
        await self._store.update(
            member_key_of(record.tenant, record.member_key),
            lambda _old: record.model_dump(mode="json"),
            create=True,
            ttl=self._record_ttl,
        )
        return record

    async def discard(self, tenant: str, key: str, token_hash: str) -> bool:
        """Deletes a candidate record that lost its claim, only while it still holds
        the ``token_hash`` its writer gave it: a registration that adopted the record
        since has replaced the hash, and the record is then its own. True when it
        deleted."""
        gone: list[bool] = []

        def write(stored: Any) -> Any:
            gone.clear()
            same = stored["token_hash"] == token_hash
            gone.append(same)
            return Store.DELETE if same else Store.KEEP

        await self._store.update(member_key_of(tenant, key), write)
        return bool(gone and gone[0])

    async def update(
        self,
        tenant: str,
        key: str,
        change: Callable[[MemberRecord], MemberRecord | None],
    ) -> MemberRecord | None:
        """A compare-and-set on one record. ``change`` returns the new record, or None
        to keep it. It may run more than once. None when there is no record."""
        seen: list[MemberRecord] = []

        def write(stored: Any) -> Any:
            seen.clear()
            old = _ours(tenant, stored)
            if old is None:
                return Store.KEEP
            new = change(old)
            if new is None:
                seen.append(old)
                return Store.KEEP
            new = new.model_copy(update={"updated_at": utc_now()})
            seen.append(new)
            return new.model_dump(mode="json")

        result = await self._store.update(
            member_key_of(tenant, key), write, ttl=self._record_ttl
        )
        return None if result is None or not seen else seen[0]

    async def _claim(
        self,
        tenant: str,
        claim: str,
        key: str,
        *,
        takeover: bool = True,
        by: str | None = None,
    ) -> str:
        """Writes the claim for ``key`` and returns the holder's key. The same key
        again re-writes it, which refreshes its TTL, and marks it ``by`` when given.
        With ``takeover``, a holder whose record is gone is replaced, by a
        compare-and-set that swaps only while the claim still names that dead key
        (keys are never reused, so it cannot revive)."""
        ttl = self._record_ttl
        seen: list[str] = []
        mine = {"key": key} if by is None else {"key": key, "by": by}

        def write(stored: Any) -> Any:
            seen.clear()
            if stored is None or stored["key"] == key:
                seen.append(key)
                return mine
            seen.append(stored["key"])
            return Store.KEEP

        await self._store.update(claim, write, create=True, ttl=ttl)
        holder = seen[0]
        if holder == key or not takeover:
            return holder
        if await self._store.get(member_key_of(tenant, holder)) is not None:
            return holder

        def take(stored: Any) -> Any:
            seen.clear()
            if stored is None or stored["key"] == holder:
                seen.append(key)
                return {"key": key}
            seen.append(stored["key"])
            return Store.KEEP

        await self._store.update(claim, take, create=True, ttl=ttl)
        return seen[0]

    async def _renew(self, claim: str, key: str) -> None:
        """Re-writes the claim with a fresh TTL, only while it still holds ``key``."""

        def write(stored: Any) -> Any:
            return dict(stored) if stored["key"] == key else Store.KEEP

        await self._store.update(claim, write, ttl=self._record_ttl)

    async def refresh(self, record: MemberRecord) -> None:
        """Gives the record's name claim, its id claim (when it has a ``member_id``)
        and its roster entry a fresh TTL, so they live as long as the record does.
        A claim another key holds is never taken. Heartbeat, register and leave call
        this after they write the record."""
        key = record.member_key
        tenant = record.tenant
        await self._renew(name_key(tenant, record.namespace, record.name), key)
        if record.member_id is not None:
            await self._renew(member_id_key(tenant, record.member_id), key)

        def write(index: Any) -> list[str]:
            index = index or []
            return index if key in index else [key, *index][:MEMBER_INDEX_MAX]

        await self._store.update(
            member_index_key(tenant), write, create=True, ttl=self._record_ttl
        )

    async def _release(self, claim: str, key: str, by: str | None = None) -> None:
        def write(stored: Any) -> Any:
            ours = stored["key"] == key and (
                by is None or stored.get("by") in (None, by)
            )
            return Store.DELETE if ours else Store.KEEP

        await self._store.update(claim, write)

    async def key_of(self, tenant: str, namespace: str, name: str) -> str | None:
        value = await self._store.get(name_key(tenant, namespace, name))
        return None if value is None else value["key"]

    async def key_of_member_id(self, tenant: str, member_id: str) -> str | None:
        value = await self._store.get(member_id_key(tenant, member_id))
        return None if value is None else value["key"]

    async def claim_name(
        self, tenant: str, namespace: str, name: str, key: str, by: str | None = None
    ) -> str:
        """Writes the claim when none exists; returns the key that holds it after.
        Another key's is returned and nothing is written: the caller reuses it or
        refuses. A holder with no record is an open name's box (MAIL-6): it is never
        taken over, a joiner adopts its key (``adoptable``). A registration marks
        its claim ``by`` its token hash, so a rename's release can tell it apart."""
        return await self._claim(
            tenant, name_key(tenant, namespace, name), key, takeover=False, by=by
        )

    async def adoptable(self, tenant: str, namespace: str, name: str) -> str | None:
        """The key a name claim holds while no member record carries it: an open
        name's box, which a join adopts (MAIL-6). None otherwise."""
        key = await self.key_of(tenant, namespace, name)
        if key is None or await self._store.get(member_key_of(tenant, key)) is not None:
            return None
        return key

    async def create(self, record: MemberRecord) -> bool:
        """Writes ``member:<key>`` only while there is none. False when one exists:
        another join or registration adopted the key first."""
        made: list[bool] = []

        def write(stored: Any) -> Any:
            made.clear()
            made.append(stored is None)
            return record.model_dump(mode="json") if stored is None else Store.KEEP

        await self._store.update(
            member_key_of(record.tenant, record.member_key),
            write,
            create=True,
            ttl=self._record_ttl,
        )
        return bool(made and made[0])

    async def claim_open(self, tenant: str, namespace: str, name: str, key: str) -> str:
        """An open name's box: the claim for ``key`` with no record, living
        ``mail_ttl``. Written only while there is no claim; returns the holder
        (``key`` when written), so two racing callers agree on one."""
        seen: list[str] = []

        def write(stored: Any) -> Any:
            seen.clear()
            seen.append(key if stored is None else stored["key"])
            return {"key": key} if stored is None else Store.KEEP

        await self._store.update(
            name_key(tenant, namespace, name),
            write,
            create=True,
            ttl=self._settings.mail_ttl,
        )
        return seen[0]

    async def touch_open(
        self, tenant: str, namespace: str, name: str, key: str
    ) -> bool:
        """Gives the claim ``mail_ttl`` more, while it names ``key``, and only
        while no record carries ``key``: a member's claim keeps its own TTL. False
        when the claim names another key or is gone."""
        claim = name_key(tenant, namespace, name)
        if await self.get(tenant, key) is not None:
            return await self.key_of(tenant, namespace, name) == key
        held: list[bool] = []

        def write(stored: Any) -> Any:
            held.clear()
            held.append(stored["key"] == key)
            return {"key": key} if held[0] else Store.KEEP

        await self._store.update(claim, write, ttl=self._settings.mail_ttl)
        if not (held and held[0]):
            return False
        # A join may adopt the key between the check and the write: the claim then
        # has mail_ttl for a moment, until this renews it.
        if await self.get(tenant, key) is not None:
            await self._renew(claim, key)
        return True

    async def revert_open(
        self, tenant: str, namespace: str, name: str, key: str
    ) -> None:
        """Puts a claim an adopting join or registration wrote back to an open
        name's box (record-less, ``mail_ttl``), after that adoption failed.
        Only while the claim still names ``key`` and no record carries it."""
        await self.touch_open(tenant, namespace, name, key)

    async def release_name(
        self,
        tenant: str,
        namespace: str,
        name: str,
        key: str,
        by: str | None = None,
    ) -> None:
        """Deletes the claim, only while it holds ``key``. With ``by``, only while no
        other registration has claimed it since: its mark is ``by`` or none."""
        await self._release(name_key(tenant, namespace, name), key, by)

    async def claim_member_id(self, tenant: str, member_id: str, key: str) -> str:
        return await self._claim(tenant, member_id_key(tenant, member_id), key)

    async def release_member_id(self, tenant: str, member_id: str, key: str) -> None:
        await self._release(member_id_key(tenant, member_id), key)

    async def set_presence(
        self,
        tenant: str,
        key: str,
        token_hash: str,
        ttl: int,
        *,
        takeover: bool = False,
        stale: str | None = None,
    ) -> bool:
        """Starts or refreshes the presence for the holder of ``token_hash``. The
        value carries that hash, and a presence another hash holds is left alone,
        so a superseded token's late call cannot shorten or replace a newer
        holder's. A ``takeover`` (a join or a registration, which just replaced the
        record's hash) writes over any; ``stale`` names one other hash it may write
        over, one seen before the record was read. True when it wrote."""
        wrote: list[bool] = []

        def write(stored: Any) -> Any:
            wrote.clear()
            held = None if stored is None else stored.get("token_hash")
            wrote.append(takeover or stored is None or held in (token_hash, stale))
            if not wrote[0]:
                return Store.KEEP
            return {"at": utc_now(), "token_hash": token_hash}

        await self._store.update(presence_key(tenant, key), write, create=True, ttl=ttl)
        return bool(wrote and wrote[0])

    async def renew_presence(
        self, tenant: str, key: str, token_hash: str, ttl: int, every: int
    ) -> bool:
        """A proof's renewal (MBR-26): writes the presence for ``token_hash`` only
        when there is none (it lapsed), or when ``token_hash`` holds it and its
        ``at`` is ``every`` seconds old or more. A presence another hash holds is a
        newer join's, and left alone. A compare-and-set, so racing proofs write it
        once. True when it wrote."""
        wrote: list[bool] = []
        now = datetime.now(UTC)

        def write(stored: Any) -> Any:
            wrote.clear()
            wrote.append(
                stored is None
                or (
                    stored.get("token_hash") == token_hash
                    and _age(stored.get("at"), now) >= every
                )
            )
            if not wrote[0]:
                return Store.KEEP
            return {"at": utc_now(), "token_hash": token_hash}

        await self._store.update(presence_key(tenant, key), write, create=True, ttl=ttl)
        return bool(wrote and wrote[0])

    async def put_grant(
        self, tenant: str, grant: str, member_key: str, token_hash: str
    ) -> None:
        """Stores a read address's grant, by its hash, for the member and the token
        it was given to, living ``join_ttl`` (MCP-36): a client joins again long
        before, so an unread grant never waits a week."""
        entry = {"member_key": member_key, "token_hash": token_hash}
        await self._store.update(
            grant_key(tenant, grant),
            lambda _old: entry,
            create=True,
            ttl=self._settings.join_ttl,
        )

    async def take_grant(self, tenant: str, grant: str) -> dict[str, Any] | None:
        """Deletes the grant's entry and returns it, or None when there is none: a
        compare-and-delete, so of two takes of one grant only one gets it."""
        taken: list[dict[str, Any]] = []

        def take(stored: Any) -> Any:
            taken.clear()
            if stored is None:
                return Store.KEEP
            taken.append(stored)
            return Store.DELETE

        await self._store.update(grant_key(tenant, grant), take, create=True)
        return taken[0] if taken else None

    async def drop_presence(
        self, tenant: str, key: str, token_hash: str, *, stale: str | None = None
    ) -> None:
        """Deletes the presence, only while it holds ``token_hash`` or ``stale``: a
        join that took the name over since has a presence of its own."""

        def write(stored: Any) -> Any:
            same = stored.get("token_hash") in (token_hash, stale)
            return Store.DELETE if same else Store.KEEP

        await self._store.update(presence_key(tenant, key), write)

    async def presence_holder(self, tenant: str, key: str) -> str | None:
        """The token hash the presence holds, or None when there is no presence."""
        value = await self._store.get(presence_key(tenant, key))
        return None if value is None else value.get("token_hash")

    async def present(self, tenant: str, keys: list[str]) -> list[bool]:
        found = await self._store.get_many(presence_key(tenant, k) for k in keys)
        return [v is not None for v in found]

    async def index(self, tenant: str, key: str) -> None:
        """Puts ``key`` first in the roster, without its older entry and without the
        members whose records are gone. Cut to ``MEMBER_INDEX_MAX``."""
        current = await self._store.get(member_index_key(tenant)) or []
        found = await self._store.get_many(member_key_of(tenant, k) for k in current)
        dead = {k for k, v in zip(current, found, strict=True) if v is None}
        drop = dead | {key}

        def write(index: Any) -> list[str]:
            kept = [k for k in index or [] if k not in drop]
            return [key, *kept][:MEMBER_INDEX_MAX]

        await self._store.update(
            member_index_key(tenant), write, create=True, ttl=self._record_ttl
        )

    async def listing(self, tenant: str) -> list[str]:
        """The tenant's roster keys, newest first."""
        return await self._store.get(member_index_key(tenant)) or []

    async def wake(self, tenant: str, key: str) -> WakeRecord | None:
        value = await self._store.get(wake_key(tenant, key))
        return None if value is None else _wake_ours(tenant, value)

    async def wakes(self, tenant: str, keys: list[str]) -> list[WakeRecord | None]:
        found = await self._store.get_many(wake_key(tenant, k) for k in keys)
        return [None if v is None else _wake_ours(tenant, v) for v in found]

    async def update_wake(
        self,
        tenant: str,
        key: str,
        change: Callable[[WakeRecord | None], WakeRecord | None],
    ) -> WakeRecord | None:
        """A compare-and-set on a box's wake, the only way one is written. ``change``
        gets the stored record (None when there is none) and returns the new one, or
        None to keep what is stored. It may run more than once. Returns what is
        stored after. A write lives ``mail_ttl`` from now and puts the box first
        in ``idx:wakes``."""
        seen: list[WakeRecord | None] = []
        wrote: list[bool] = []

        def write(stored: Any) -> Any:
            seen.clear()
            wrote.clear()
            old = None if stored is None else _wake_ours(tenant, stored)
            new = change(old)
            wrote.append(new is not None)
            if new is None:
                seen.append(old)
                return Store.KEEP
            seen.append(new)
            return new.model_dump(mode="json")

        await self._store.update(
            wake_key(tenant, key), write, create=True, ttl=self._settings.mail_ttl
        )
        if wrote and wrote[0]:
            await self._index_wake(tenant, key)
        return seen[0] if seen else None

    async def clear_wake(self, tenant: str, key: str) -> None:
        """Deletes the box's wake. Its ``idx:wakes`` entry goes with the next write."""
        await self._store.delete(wake_key(tenant, key))

    async def _index_wake(self, tenant: str, key: str) -> None:
        current = await self._store.get(wake_index_key(tenant)) or []
        found = await self._store.get_many(wake_key(tenant, k) for k in current)
        dead = {k for k, v in zip(current, found, strict=True) if v is None}
        drop = dead | {key}

        def write(index: Any) -> list[str]:
            kept = [k for k in index or [] if k not in drop]
            return [key, *kept][:MEMBER_INDEX_MAX]

        await self._store.update(
            wake_index_key(tenant),
            write,
            create=True,
            ttl=self._settings.mail_ttl,
        )

    async def wake_listing(self, tenant: str) -> list[str]:
        """The keys of the tenant's boxes with a wake record, newest first."""
        return await self._store.get(wake_index_key(tenant)) or []
