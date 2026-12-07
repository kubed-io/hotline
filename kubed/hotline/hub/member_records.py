"""Members in kubed-mcp's ``Store``: records, name and id claims, presence and the
roster (MBR-1, MBR-2). The only module that builds a member key or reads a member
TTL.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from kubed.mcp.store import Store

from ..config import MembersSettings
from ..domain import MemberRecord, utc_now

# How many keys the roster keeps (MBR-2).
MEMBER_INDEX_MAX = 1000

INDEX = "idx:members"


def member_key_of(key: str) -> str:
    return f"member:{key}"


def presence_key(key: str) -> str:
    return f"presence:{key}"


def name_key(namespace: str, name: str) -> str:
    return f"name:{namespace}/{name}"


def member_id_key(member_id: str) -> str:
    return f"mid:{member_id}"


class MemberRecords:
    """Every write is a ``Store.update``. No method lists keys."""

    def __init__(self, store: Store, settings: MembersSettings) -> None:
        self._store = store
        self._settings = settings

    @property
    def _record_ttl(self) -> int:
        s = self._settings
        return max(s.ttl, s.join_ttl) + s.undelivered_ttl

    async def get(self, key: str) -> MemberRecord | None:
        value = await self._store.get(member_key_of(key))
        return None if value is None else MemberRecord.model_validate(value)

    async def get_many(self, keys: list[str]) -> list[MemberRecord | None]:
        found = await self._store.get_many(member_key_of(k) for k in keys)
        return [None if v is None else MemberRecord.model_validate(v) for v in found]

    async def write(self, record: MemberRecord) -> MemberRecord:
        """Creates or replaces ``member:<key>``."""
        await self._store.update(
            member_key_of(record.member_key),
            lambda _old: record.model_dump(mode="json"),
            create=True,
            ttl=self._record_ttl,
        )
        return record

    async def discard(self, key: str, token_hash: str) -> bool:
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

        await self._store.update(member_key_of(key), write)
        return bool(gone and gone[0])

    async def update(
        self, key: str, change: Callable[[MemberRecord], MemberRecord | None]
    ) -> MemberRecord | None:
        """A compare-and-set on one record. ``change`` returns the new record, or None
        to keep it. It may run more than once. None when there is no record."""
        seen: list[MemberRecord] = []

        def write(stored: Any) -> Any:
            seen.clear()
            old = MemberRecord.model_validate(stored)
            new = change(old)
            if new is None:
                seen.append(old)
                return Store.KEEP
            new = new.model_copy(update={"updated_at": utc_now()})
            seen.append(new)
            return new.model_dump(mode="json")

        result = await self._store.update(
            member_key_of(key), write, ttl=self._record_ttl
        )
        return None if result is None else seen[0]

    async def _claim(self, claim: str, key: str, *, takeover: bool = True) -> str:
        """Writes the claim for ``key`` and returns the holder's key. The same key
        again re-writes it, which refreshes its TTL. With ``takeover``, a holder whose
        record is gone is replaced, by a compare-and-set that swaps only while the
        claim still names that dead key (keys are never reused, so it cannot
        revive)."""
        ttl = self._record_ttl
        seen: list[str] = []

        def write(stored: Any) -> Any:
            seen.clear()
            if stored is None or stored["key"] == key:
                seen.append(key)
                return {"key": key}
            seen.append(stored["key"])
            return Store.KEEP

        await self._store.update(claim, write, create=True, ttl=ttl)
        holder = seen[0]
        if holder == key or not takeover:
            return holder
        if await self._store.get(member_key_of(holder)) is not None:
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
            return {"key": key} if stored["key"] == key else Store.KEEP

        await self._store.update(claim, write, ttl=self._record_ttl)

    async def refresh(self, record: MemberRecord) -> None:
        """Gives the record's name claim, its id claim (when it has a ``member_id``)
        and its roster entry a fresh TTL, so they live as long as the record does.
        A claim another key holds is never taken. Heartbeat, register and leave call
        this after they write the record."""
        key = record.member_key
        await self._renew(name_key(record.namespace, record.name), key)
        if record.member_id is not None:
            await self._renew(member_id_key(record.member_id), key)

        def write(index: Any) -> list[str]:
            index = index or []
            return index if key in index else [key, *index][:MEMBER_INDEX_MAX]

        await self._store.update(INDEX, write, create=True, ttl=self._record_ttl)

    async def _release(self, claim: str, key: str) -> None:
        def write(stored: Any) -> Any:
            return Store.DELETE if stored["key"] == key else Store.KEEP

        await self._store.update(claim, write)

    async def key_of(self, namespace: str, name: str) -> str | None:
        value = await self._store.get(name_key(namespace, name))
        return None if value is None else value["key"]

    async def key_of_member_id(self, member_id: str) -> str | None:
        value = await self._store.get(member_id_key(member_id))
        return None if value is None else value["key"]

    async def claim_name(self, namespace: str, name: str, key: str) -> str:
        """Writes the claim when none exists; returns the key that holds it after.
        Another key's is returned and nothing is written: the caller reuses it or
        refuses. A holder with no record is an open name's box (MAIL-6): it is never
        taken over, a joiner adopts its key (``adoptable``)."""
        return await self._claim(name_key(namespace, name), key, takeover=False)

    async def adoptable(self, namespace: str, name: str) -> str | None:
        """The key a name claim holds while no member record carries it: an open
        name's box, which a join adopts (MAIL-6). None otherwise."""
        key = await self.key_of(namespace, name)
        if key is None or await self._store.get(member_key_of(key)) is not None:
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
            member_key_of(record.member_key), write, create=True, ttl=self._record_ttl
        )
        return bool(made and made[0])

    async def claim_open(self, namespace: str, name: str, key: str) -> str:
        """An open name's box: the claim for ``key`` with no record, living
        ``undelivered_ttl``. Written only while there is no claim; returns the holder
        (``key`` when written), so two racing callers agree on one."""
        seen: list[str] = []

        def write(stored: Any) -> Any:
            seen.clear()
            seen.append(key if stored is None else stored["key"])
            return {"key": key} if stored is None else Store.KEEP

        await self._store.update(
            name_key(namespace, name),
            write,
            create=True,
            ttl=self._settings.undelivered_ttl,
        )
        return seen[0]

    async def touch_open(self, namespace: str, name: str, key: str) -> bool:
        """Gives the claim ``undelivered_ttl`` more, while it names ``key``, and only
        while no record carries ``key``: a member's claim keeps its own TTL. False
        when the claim names another key or is gone."""
        claim = name_key(namespace, name)
        if await self.get(key) is not None:
            return await self.key_of(namespace, name) == key
        held: list[bool] = []

        def write(stored: Any) -> Any:
            held.clear()
            held.append(stored["key"] == key)
            return {"key": key} if held[0] else Store.KEEP

        await self._store.update(claim, write, ttl=self._settings.undelivered_ttl)
        if not (held and held[0]):
            return False
        # A join may adopt the key between the check and the write: the claim then
        # has undelivered_ttl for a moment, until this renews it.
        if await self.get(key) is not None:
            await self._renew(claim, key)
        return True

    async def revert_open(self, namespace: str, name: str, key: str) -> None:
        """Puts a claim an adopting join or registration wrote back to an open
        name's box (record-less, ``undelivered_ttl``), after that adoption failed.
        Only while the claim still names ``key`` and no record carries it."""
        await self.touch_open(namespace, name, key)

    async def release_name(self, namespace: str, name: str, key: str) -> None:
        """Deletes the claim, only while it holds ``key``."""
        await self._release(name_key(namespace, name), key)

    async def claim_member_id(self, member_id: str, key: str) -> str:
        return await self._claim(member_id_key(member_id), key)

    async def release_member_id(self, member_id: str, key: str) -> None:
        await self._release(member_id_key(member_id), key)

    async def set_presence(
        self, key: str, token_hash: str, ttl: int, *, takeover: bool = False
    ) -> bool:
        """Starts or refreshes the presence for the holder of ``token_hash``. The
        value carries that hash, and a presence another hash holds is left alone,
        so a superseded token's late call cannot shorten or replace a newer
        holder's. A ``takeover`` (a join or a registration, which just replaced the
        record's hash) writes over any. True when it wrote."""
        wrote: list[bool] = []

        def write(stored: Any) -> Any:
            wrote.clear()
            ours = stored is None or stored.get("token_hash") == token_hash
            wrote.append(takeover or ours)
            if not wrote[0]:
                return Store.KEEP
            return {"at": utc_now(), "token_hash": token_hash}

        await self._store.update(presence_key(key), write, create=True, ttl=ttl)
        return bool(wrote and wrote[0])

    async def drop_presence(self, key: str, token_hash: str) -> None:
        """Deletes the presence, only while it holds ``token_hash``: a join that took
        the name over since has a presence of its own."""

        def write(stored: Any) -> Any:
            same = stored.get("token_hash") == token_hash
            return Store.DELETE if same else Store.KEEP

        await self._store.update(presence_key(key), write)

    async def present(self, keys: list[str]) -> list[bool]:
        found = await self._store.get_many(presence_key(k) for k in keys)
        return [v is not None for v in found]

    async def index(self, key: str) -> None:
        """Puts ``key`` first in the roster, without its older entry and without the
        members whose records are gone. Cut to ``MEMBER_INDEX_MAX``."""
        current = await self._store.get(INDEX) or []
        found = await self._store.get_many(member_key_of(k) for k in current)
        dead = {k for k, v in zip(current, found, strict=True) if v is None}
        drop = dead | {key}

        def write(index: Any) -> list[str]:
            kept = [k for k in index or [] if k not in drop]
            return [key, *kept][:MEMBER_INDEX_MAX]

        await self._store.update(INDEX, write, create=True, ttl=self._record_ttl)

    async def listing(self) -> list[str]:
        """The roster's keys, newest first."""
        return await self._store.get(INDEX) or []
