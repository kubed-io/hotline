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

import asyncio
import logging
import re
import secrets
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from kubed.mcp.store import StoreConflict

from ..backends import BackendRegistry
from ..config import MembersSettings
from ..domain import (
    MEMBER_TOOLS,
    TOOL_NAME,
    Heartbeat,
    InvalidRequest,
    Joined,
    MemberForbidden,
    MemberNotFound,
    MemberRecord,
    NameTaken,
    Registration,
    WakeRecord,
    hash_token,
    new_id,
    new_token,
    slug_of,
    token_matches,
    utc_now,
)
from ..domain.members import HARNESS, MAX_MEMBER_ID, NAME_MAX, SLUG, has_control
from .member_records import MemberRecords
from .wakes import Wakes

log = logging.getLogger(__name__)

# What a left member is told by every call that needs it present (MBR-3).
LEFT = "the member has left"

# Seconds a proof leaves a presence unwritten after its last write (MBR-26): many
# calls within a minute write it once, as the hooks' heartbeat does (MBR-8).
RENEW_EVERY = 60

# Each pass of a join or a registration sees what the last one lost to, so the passes
# end; only a store that keeps answering StoreConflict (many writers of one record)
# can use them all, and then the caller gets that StoreConflict.
ATTEMPTS = 8

# Seconds to wait after a pass that found a holder it could not take (a rename or a
# join that is about to finish), one per pass. Bounded, so it is a 503 and never a
# takeover: a holder mid-rename can't be told from a leftover claim. Tests patch it.
BACKOFF = (0.005, 0.01, 0.02, 0.04, 0.04, 0.04, 0.04, 0.04)

# What new_id("mbr") mints; anything else is no member, and never reaches the store.
MEMBER_KEY = re.compile(r"mbr_[0-9a-f]{32}")

SLICES = 8  # a member key is 32 hex digits: eight slices of four

BOUND = (
    "This session is bound to a joined member; it heartbeats with that member's token."
)

# MCP-36: a one-use read address's grant, ``nxt_`` and 32 lowercase hex digits.
GRANT_PREFIX = "nxt_"
GRANT = re.compile(r"nxt_[0-9a-f]{32}")

# MBR-24: a ``member_id`` a session joins over MCP with. It quotes nothing sent.
MEMBER_ID_SHAPE = "member_id is <harness>:<session id>, the harness a lowercase slug"


@dataclass(frozen=True)
class Member:
    record: MemberRecord
    online: bool
    wake: WakeRecord | None = None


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
        wakes: Wakes,
    ) -> None:
        self._records = records
        self._settings = settings
        self._backends = backends
        self._wakes = wakes

    # -- register and join --------------------------------------------------

    @staticmethod
    def harness_of(member_id: str) -> str:
        """The harness ``member_id`` names: its part before the first ``:`` (MBR-24).

        Raises:
            InvalidRequest: no ``:``, an empty session id, or a harness that isn't a
                lowercase slug; the text quotes nothing.
        """
        harness, colon, session = member_id.partition(":")
        if not (colon and session and re.fullmatch(HARNESS, harness)):
            raise InvalidRequest(MEMBER_ID_SHAPE)
        return harness

    async def grant(self, tenant: str, member_key: str, token_hash: str) -> str:
        """A new one-use read address's grant (MCP-36) for the member and the token
        hash it holds now: only its SHA-256 is stored. A later join, which mints a
        new token, ends it."""
        grant = f"{GRANT_PREFIX}{secrets.token_hex(16)}"
        await self._records.put_grant(tenant, grant, member_key, token_hash)
        return grant

    async def redeem(self, tenant: str, grant: str) -> MemberRecord:
        """The member a read address's ``grant`` proves, renewed (MBR-26), and the
        grant spent: it is taken before anything is checked, so it reads once.

        Raises:
            MemberNotFound: the grant is malformed (no store call), spent, unknown
                or another tenant's; its record is gone or has left; or a later
                join has replaced the token it was given for. One text for all.
        """
        if not GRANT.fullmatch(grant):
            raise MemberNotFound("no such member")
        entry = await self._records.take_grant(tenant, grant)
        if entry is None:
            raise MemberNotFound("no such member")
        record = await self._records.get(tenant, entry["member_key"])
        if record is None or record.left or record.token_hash != entry["token_hash"]:
            raise MemberNotFound("no such member")
        await self.renew(record)
        return record

    async def register(self, tenant: str, reg: Registration) -> Joined:
        """A join without a ``member_id``, a session registering itself with one."""
        token = new_token()
        once = self._join_once if reg.member_id is None else self._register_once
        conflict: StoreConflict | None = None
        # A rename's old name still to release: kept across passes, so a failed
        # release is retried and never reported as a success.
        memo: dict[str, tuple[MemberRecord, str, str, str]] = {}
        for attempt in range(ATTEMPTS):
            if attempt:
                await asyncio.sleep(BACKOFF[attempt - 1])
            try:
                if "rename" in memo:
                    return await self._finish_rename(memo, token)
                got = await once(tenant, reg, token, hash_token(token), memo)
            except StoreConflict as lost:
                conflict = lost
                continue
            if got is not None:
                return got
        raise conflict or StoreConflict("the directory is busy; try again")

    def _reserved(self, tenant: str, namespace: str, name: str) -> bool:
        """A name no member takes: a membership tool's (MCP-4) or a configured
        agent's (MAIL-15)."""
        return name in MEMBER_TOOLS or self._configured(tenant, namespace, name)

    def _configured(self, tenant: str, namespace: str, name: str) -> bool:
        return any(
            a.namespace == namespace and a.name == name
            for a in self._backends.agents_in(tenant)
        )

    async def _begin(self, record: MemberRecord, ttl: int) -> None:
        """Where a presence starts: its wake is cleared and its ``lapse:`` timer set
        (MAIL-7, MAIL-16). The record is written, so a visible presence has one."""
        await self._records.set_presence(
            record.tenant, record.member_key, record.token_hash, ttl, takeover=True
        )
        # ``leave_member`` reads the newest record, so it can land between the write
        # that made ``record`` and this presence: a left record keeps none.
        now = await self._records.get(record.tenant, record.member_key)
        if now is not None and now.left:
            await self._records.drop_presence(
                record.tenant, record.member_key, record.token_hash
            )
            return
        await self._records.index(record.tenant, record.member_key)
        await self._records.refresh(record)
        await self._wakes.present(record.tenant, record.member_key, ttl)

    async def _update_if(
        self,
        tenant: str,
        key: str,
        allowed: Callable[[MemberRecord], bool],
        change: Callable[[MemberRecord], MemberRecord],
    ) -> tuple[MemberRecord | None, bool]:
        """A compare-and-set that changes the record only while ``allowed`` holds of
        what is stored, as the write sees it. ``(record, applied)``: no record when it
        is gone, else the new one, or the stored one when ``allowed`` was false."""
        applied: list[bool] = []

        def run(old: MemberRecord) -> MemberRecord | None:
            applied.clear()
            applied.append(allowed(old))
            return change(old) if applied[0] else None

        record = await self._records.update(tenant, key, run)
        return record, bool(applied and applied[0])

    async def _join_once(
        self,
        tenant: str,
        reg: Registration,
        token: str,
        token_hash: str,
        memo: Any = None,
    ) -> Joined | None:
        namespace, name = reg.namespace, reg.name
        assert name is not None  # a join's name is required by Registration
        if name in MEMBER_TOOLS:
            raise NameTaken(TOOL_NAME)
        if self._configured(tenant, namespace, name):
            raise NameTaken("that name belongs to a configured agent")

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
                    "accepts": reg.accepts,
                    "token_hash": token_hash,
                }
            )

        holder_key = await self._records.key_of(tenant, namespace, name)
        holder = (
            None if holder_key is None else await self._records.get(tenant, holder_key)
        )
        if holder is not None:
            # A live holder: no candidate is made, so nothing is left behind. It is
            # only taken over while it still has the name this pass read.
            updated, applied = await self._update_if(
                tenant,
                holder.member_key,
                lambda old: old.namespace == namespace and old.name == name,
                replace,
            )
            if updated is None or not applied:
                return None  # it expired or was renamed under us: look again
            if holder.member_id is not None:
                await self._records.release_member_id(
                    tenant, holder.member_id, holder.member_key
                )
            await self._begin(updated, self._settings.join_ttl)
            return _joined_of(updated, token)
        # A claim with no record is an open name's box: its key is adopted, so the
        # mail waiting in it stays reachable (MAIL-6).
        adopting = holder_key is not None
        key = holder_key if holder_key is not None else new_id("mbr")
        now = utc_now()
        candidate = MemberRecord(
            tenant=tenant,
            member_key=key,
            namespace=namespace,
            name=name,
            harness=reg.harness,
            joined=True,
            title=reg.title,
            status=reg.status,
            labels=reg.labels,
            accepts=reg.accepts,
            token_hash=token_hash,
            created_at=now,
            updated_at=now,
        )
        if adopting:
            if not await self._records.create(candidate):  # before the claim
                return None  # another join adopted it first: look again
        else:
            await self._records.write(candidate)  # before the claim
        try:
            won = await self._records.claim_name(tenant, namespace, name, key) == key
        except Exception:
            await self._records.discard(tenant, key, token_hash)
            if adopting:
                await self._records.revert_open(tenant, namespace, name, key)
            raise
        if won:
            await self._begin(candidate, self._settings.join_ttl)
            return _joined_of(candidate, token)
        # Lost the race: the winner's record is live (it was written first).
        await self._records.discard(tenant, key, token_hash)
        if adopting:
            await self._records.revert_open(tenant, namespace, name, key)
        return None

    @staticmethod
    def _derived(
        title: str, harness: str | None, namespace: str, key: str
    ) -> Iterator[str]:
        """Names for a session with no alias: from its title, else
        ``<harness>-<namespace>``; a taken one gets the next four hex digits of the
        key appended."""
        base = slug_of(title)
        parts = [key[4 + 4 * i : 8 + 4 * i] for i in range(SLICES)]
        if base:
            yield base
        else:
            base = f"{harness}-{namespace}"
        for part in parts:
            base = f"{base[: NAME_MAX - 5].rstrip('-')}-{part}"
            yield base

    async def _register_once(
        self,
        tenant: str,
        reg: Registration,
        token: str,
        token_hash: str,
        memo: dict[str, tuple[MemberRecord, str, str, str]],
    ) -> Joined | None:
        member_id = reg.member_id
        assert member_id is not None and reg.harness is not None
        namespace = reg.namespace
        if reg.alias in MEMBER_TOOLS:
            raise NameTaken(TOOL_NAME)
        if reg.alias is not None and self._configured(tenant, namespace, reg.alias):
            raise NameTaken("that name belongs to a configured agent")
        held = await self._records.key_of_member_id(tenant, member_id)
        old = None if held is None else await self._records.get(tenant, held)
        if old is not None and old.joined:
            if old.member_id == member_id and not old.left:
                # A joined member keeps its name and its token (MBR-1, MBR-16).
                raise NameTaken(BOUND)
            # The claim is a stale bind (a join took the member since, or the
            # member left): let it go.
            await self._records.release_member_id(tenant, member_id, old.member_key)
            old = None
        adopted = None
        first_name = None
        if old is None:
            # An open name's box has a key already: the registration takes it (MAIL-6).
            # Only the first name tried can: later derived names hang off the key.
            first_name = reg.alias or slug_of(reg.title)
            if first_name and not self._reserved(tenant, namespace, first_name):
                adopted = await self._records.adoptable(tenant, namespace, first_name)
        key = old.member_key if old is not None else adopted or new_id("mbr")
        adopted_name = first_name if adopted is not None else None
        derived = self._derived(reg.title, reg.harness, namespace, key)
        if reg.alias is not None:
            names: Iterator[str] = iter([reg.alias])
        elif (
            old is not None
            and old.namespace == namespace
            and _keeps(old.name, reg.title, key)
        ):
            names = _chain([old.name], derived)
        elif old is not None and old.namespace == namespace:
            names = _chain(derived, [old.name])  # no free name: it keeps its own
        else:
            names = derived
        if old is None:
            first = next(names)
            names = _chain([first], names)
            now = utc_now()
            record = MemberRecord(
                tenant=tenant,
                member_key=key,
                namespace=namespace,
                name=first,  # tentative: set for good once the claim is won
                member_id=member_id,
                harness=reg.harness,
                title=reg.title,
                status=reg.status,
                labels=reg.labels,
                accepts=reg.accepts,
                token_hash=token_hash,
                created_at=now,
                updated_at=now,
            )
            if adopted is None:
                await self._records.write(record)  # before any claim
            elif not await self._records.create(record):
                return None  # another join or registration adopted it first
        won: str | None = None
        try:
            if (
                old is None
                and await self._records.claim_member_id(tenant, member_id, key) != key
            ):
                # Another registration of this session won: join its record.
                await self._records.discard(tenant, key, token_hash)
                return None
            got = await self._claim_a_name(
                tenant, reg, key, names, retry=old is None, by=token_hash
            )
            if got is None:
                # An alias a box holds, made since the pass began: look again.
                await self._abandon(
                    tenant, key, token_hash, member_id, namespace, None, adopted_name
                )
                return None
            won = chosen = got

            def replace(rec: MemberRecord) -> MemberRecord:
                # An alias names it; so does one it kept for want of a title.
                aliased = reg.alias is not None or (
                    not slug_of(reg.title) and rec.aliased and rec.name == chosen
                )
                return rec.model_copy(
                    update={
                        "name": chosen,
                        "namespace": namespace,
                        "harness": reg.harness,
                        "joined": False,
                        "aliased": aliased,
                        "left": False,
                        "title": reg.title,
                        "status": reg.status,
                        "labels": reg.labels,
                        "accepts": reg.accepts,
                        "token_hash": token_hash,
                    }
                )

            updated, applied = await self._update_if(
                tenant,
                key,
                lambda rec: rec.member_id == member_id and not rec.joined,
                replace,
            )
        except Exception:
            if old is None:
                await self._abandon(
                    tenant, key, token_hash, member_id, namespace, won, adopted_name
                )
            raise
        if updated is None or not applied:
            # The record expired, or a join took it: look again. A name claimed for a
            # record that doesn't carry it is let go, or it would stay held.
            if updated is not None and (updated.namespace, updated.name) != (
                namespace,
                won,
            ):
                await self._records.release_name(tenant, namespace, won, key)
            return None
        if old is not None and (old.namespace, old.name) != (namespace, won):
            # A crash between the record write above and this release leaves the old
            # claim held until its TTL: accepted, it is rare.
            memo["rename"] = (updated, old.namespace, old.name, old.token_hash)
            return await self._finish_rename(memo, token)
        await self._begin(updated, self._settings.ttl)
        return _joined_of(updated, token)

    async def _finish_rename(
        self, memo: dict[str, tuple[MemberRecord, str, str, str]], token: str
    ) -> Joined:
        """Releases the old name's claim (only while it names this key, and no
        registration since the old record's has claimed it: a racing one of the same
        session may have named it again), then starts the presence. A raise leaves
        ``memo`` for the next pass: the client is never told a rename succeeded
        while the old name is still held."""
        record, namespace, name, by = memo["rename"]
        await self._records.release_name(
            record.tenant, namespace, name, record.member_key, by=by
        )
        del memo["rename"]
        await self._begin(record, self._settings.ttl)
        return _joined_of(record, token)

    async def _claim_a_name(
        self,
        tenant: str,
        reg: Registration,
        key: str,
        names: Iterator[str],
        *,
        retry: bool,
        by: str,
    ) -> str | None:
        """The first name that is free; None when an alias is held by an open box a
        new registration could adopt, so the caller looks again."""
        for name in names:
            if self._reserved(tenant, reg.namespace, name):
                continue  # a derived name; an alias was refused before any write
            holder = await self._records.claim_name(
                tenant, reg.namespace, name, key, by=by
            )
            if holder == key:
                return name
            if reg.alias is not None:
                if retry and await self._records.adoptable(tenant, reg.namespace, name):
                    return None
                raise NameTaken("that name is taken")
        raise NameTaken("no free name; give an alias")

    async def _abandon(
        self,
        tenant: str,
        key: str,
        token_hash: str,
        member_id: str,
        namespace: str,
        name: str | None,
        adopted_name: str | None = None,
    ) -> None:
        """A registration that failed leaves nothing behind: no record, no id claim,
        no name claim. A record another registration adopted meanwhile (its hash is no
        longer ours) is theirs. A name it adopted from an open box goes back to being
        one (``revert_open``), so the mail waiting in it stays reachable."""
        if await self._records.discard(tenant, key, token_hash):
            await self._records.release_member_id(tenant, member_id, key)
            if adopted_name is not None:
                await self._records.revert_open(tenant, namespace, adopted_name, key)
            if name is not None and name != adopted_name:
                await self._records.release_name(tenant, namespace, name, key)

    # -- heartbeat, bind, leave ---------------------------------------------

    async def authorise(self, tenant: str, key: str, token: str | None) -> MemberRecord:
        """The record of ``key`` when ``token`` is its current one. A key that isn't
        one, or whose record is gone, is ``MemberNotFound``; a wrong or superseded
        token is ``MemberForbidden``."""
        if not MEMBER_KEY.fullmatch(key):
            raise MemberNotFound("no such member")
        record = await self._records.get(tenant, key)
        if record is None:
            raise MemberNotFound("no such member")
        if not token_matches(record, token):
            raise MemberForbidden("the member token is missing, wrong or superseded")
        return record

    async def identify(self, tenant: str, key: str | None, token: str | None) -> str:
        """The address (``<namespace>/<name>``) of the member that ``key`` and ``token``
        prove, for a send: ``authorise``, and a member that has left is refused as
        ``heartbeat`` refuses it. No key is ``MemberNotFound``, so a token alone never
        falls back to a self-asserted caller."""
        if key is None:
            raise MemberNotFound("no such member")
        record = await self.authorise(tenant, key, token)
        if record.left:
            raise MemberForbidden(LEFT)
        return f"{record.namespace}/{record.name}"

    async def prove(
        self,
        tenant: str,
        *,
        key: str | None = None,
        token: str | None = None,
        member_id: str | None = None,
    ) -> MemberRecord:
        """The record of the member a request proves, renewed (MBR-26): by ``key``
        and ``token`` when either is given (``identify``'s refusals), else by a
        session's ``member_id``, its credential (MBR-1). A ``member_id`` that names
        no member is ``MemberNotFound``, and one whose member has left
        ``MemberForbidden``. A runner-joined member bound to the session is
        ``NameTaken(BOUND)``: only the runner's token proves it, as a join by that
        ``member_id`` is refused. No text quotes what was sent."""
        if key is not None or token is not None:
            if key is None:
                raise MemberNotFound("no such member")
            record = await self.authorise(tenant, key, token)
        else:
            record = await self._of_member_id(tenant, member_id)
            if record.joined and not record.left:
                raise NameTaken(BOUND)
        if record.left:
            raise MemberForbidden(LEFT)
        await self.renew(record)
        return record

    async def _of_member_id(self, tenant: str, member_id: object) -> MemberRecord:
        """The record the session ``member_id`` holds; anything not a session's
        ``member_id`` reaches no store."""
        if not (isinstance(member_id, str) and _a_member_id(member_id)):
            raise MemberNotFound("no such member")
        key = await self._records.key_of_member_id(tenant, member_id)
        record = None if key is None else await self._records.get(tenant, key)
        if record is None or record.member_id != member_id:
            raise MemberNotFound("no such member")
        return record

    async def renew(self, record: MemberRecord) -> None:
        """Renews the presence of a member a request just proved (MBR-26): written
        only when it is gone (a lapse) or ``RENEW_EVERY`` seconds old and held by the
        record's token, and the lapse timer moved only then (``Wakes.present``). The
        record is never written, so it lives ``record_ttl`` from its last join.

        It never raises, cancellation aside: a failure is one WARNING naming its
        type, and the call that proved the member goes on."""
        tenant, key = record.tenant, record.member_key
        ttl = self._settings.join_ttl if record.joined else self._settings.ttl
        try:
            wrote = await self._records.renew_presence(
                tenant, key, record.token_hash, ttl, RENEW_EVERY
            )
            if not wrote:
                return
            # A leave or a join may have landed since the proof: this token's
            # presence must not stay beside a record that is left or another's.
            now = await self._records.get(tenant, key)
            if now is None or now.left or now.token_hash != record.token_hash:
                await self._records.drop_presence(tenant, key, record.token_hash)
                return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - the proven call goes on
            log.warning("a member's presence wasn't renewed (%s)", type(exc).__name__)
            return
        await self._wakes.present(tenant, key, ttl)

    async def heartbeat(
        self, tenant: str, key: str, token: str | None, change: Heartbeat
    ) -> None:
        """Refreshes the presence (it revives a lapsed one while the record lives),
        and changes the title, status or binding given. An expired record is not
        found: nothing here writes one back. The write re-checks the token and
        ``left`` it was authorised on, as another call may land in between."""
        record = await self.authorise(tenant, key, token)
        if record.left:
            raise MemberForbidden(LEFT)
        bound = change.member_id
        if bound is not None:
            if not record.joined:
                if bound != record.member_id:
                    raise InvalidRequest("a registered member's member_id is its own")
                bound = None
            elif await self._records.claim_member_id(tenant, bound, key) != key:
                raise NameTaken("that member_id is bound to another member")

        def apply(old: MemberRecord) -> MemberRecord:
            fields: dict[str, object] = {}
            if change.title is not None:
                fields["title"] = change.title
            if change.status is not None:
                fields["status"] = change.status
            if bound is not None:
                fields["member_id"] = bound
            return old.model_copy(update=fields)

        updated, applied = await self._update_if(
            tenant,
            key,
            lambda old: old.token_hash == record.token_hash and not old.left,
            apply,
        )
        if updated is None or not applied:
            # Only while the claim names this key; a record that doesn't carry the id
            # leaves it a stale bind that would lock the session out.
            if bound is not None and (updated is None or updated.member_id != bound):
                await self._records.release_member_id(tenant, bound, key)
            if updated is None:
                raise MemberNotFound("no such member")
            raise MemberForbidden("the member token is superseded, or it has left")
        if bound is not None and record.member_id not in (None, bound):
            await self._records.release_member_id(tenant, record.member_id, key)
        if change.title is not None:
            updated = await self._retitle(updated)
        ttl = self._settings.ttl
        if not await self._records.set_presence(tenant, key, record.token_hash, ttl):
            # Another token's presence is there: a join took the name over since the
            # write above (leave it be), or a stale write left its own over ours.
            # Only the hash seen before the record read is taken back: one written
            # after it is a newer join's (#52).
            seen = await self._records.presence_holder(tenant, key)
            now = await self._records.get(tenant, key)
            if now is None or now.token_hash != record.token_hash or now.left:
                return
            await self._records.set_presence(
                tenant, key, record.token_hash, ttl, stale=seen
            )
        # A leave or a join may have landed since the write: this token's presence
        # must not stay beside a record that is left or another's.
        now = await self._records.get(tenant, key)
        if now is None or now.left or now.token_hash != record.token_hash:
            await self._records.drop_presence(tenant, key, record.token_hash)
            return
        await self._records.refresh(updated)
        await self._wakes.present(tenant, key, ttl)

    async def _retitle(self, record: MemberRecord) -> MemberRecord:
        """A heartbeat's title renames a session it no longer names (MBR-1), as a
        registration with that title would: the first free derived name is claimed,
        written while the record still has the name it had, and the old name
        released. A member that joined, or that an alias named, keeps its name, and
        so does one that finds no free name. Returns the record as it is after."""
        if (
            record.joined
            or record.aliased
            or record.member_id is None
            or _keeps(record.name, record.title, record.member_key)
        ):
            return record
        tenant, key, namespace, before = (
            record.tenant,
            record.member_key,
            record.namespace,
            record.name,
        )
        by = record.token_hash
        for name in self._derived(record.title, record.harness, namespace, key):
            if self._reserved(tenant, namespace, name):
                continue
            holder = await self._records.claim_name(tenant, namespace, name, key, by=by)
            if holder == key:
                break
        else:
            return record  # no free name: it keeps the one it has
        updated, applied = await self._update_if(
            tenant,
            key,
            lambda old: (
                old.token_hash == by
                and not old.left
                and (old.namespace, old.name) == (namespace, before)
            ),
            lambda old: old.model_copy(update={"name": name}),
        )
        if updated is None or not applied:
            # A registration or a leave landed since: the name claimed for a record
            # that doesn't carry it is let go, or it would stay held.
            if updated is None or (updated.namespace, updated.name) != (
                namespace,
                name,
            ):
                await self._records.release_name(tenant, namespace, name, key)
            return record if updated is None else updated
        await self._records.release_name(tenant, namespace, before, key, by=by)
        return updated

    async def leave(self, tenant: str, key: str, token: str | None) -> None:
        """Ends the presence and marks the record ``left``; a second leave changes
        nothing. The token stays good for this alone, and only while it is current."""
        record = await self.authorise(tenant, key, token)
        if record.left:
            return
        await self._leave(record)

    async def leave_member(self, tenant: str, member_id: str) -> MemberRecord:
        """``leave`` of the session ``member_id`` names, with no token: the session's
        ``member_id`` is its proof (MBR-25). Returns the record, left; one that had
        left already is returned as it is. A join of the session that lands in
        between is left too: it came first.

        Raises:
            MemberNotFound: no member holds ``member_id`` (one that isn't a
                ``member_id`` reaches no store), or its record is gone.
            NameTaken: a runner joined the member and bound it to the session
                (``BOUND``): its job leaves it, never the session (MBR-16).
        """
        if not _a_member_id(member_id):
            raise MemberNotFound("no such member")
        for _ in range(ATTEMPTS):
            key = await self._records.key_of_member_id(tenant, member_id)
            record = None if key is None else await self._records.get(tenant, key)
            if record is None or record.member_id != member_id:
                raise MemberNotFound("no such member")
            if record.joined and not record.left:
                raise NameTaken(BOUND)  # the runner's job leaves it, as join refuses
            if record.left:
                return record
            try:
                left = await self._leave(record)
            except MemberForbidden:
                continue  # a join gave it a new token since the read: again
            if left is None:
                raise MemberNotFound("no such member")
            return left
        raise StoreConflict("the directory is busy; try again")

    async def _leave(self, record: MemberRecord) -> MemberRecord | None:
        """Marks ``record`` left and ends its presence, while its token is still
        the one ``record`` holds. Returns the record as written, or None when it is
        gone.

        Raises:
            MemberForbidden: another token has the record now.
        """
        tenant, key = record.tenant, record.member_key
        updated, applied = await self._update_if(
            tenant,
            key,
            lambda old: old.token_hash == record.token_hash,
            lambda old: old.model_copy(update={"left": True}),
        )
        if updated is None:
            return None
        if not applied:
            raise MemberForbidden("the member token is superseded")
        # Racing joins can leave an older token's presence (#52): it goes too while
        # the record is still this one. A hash seen before the record read that
        # isn't this token's is a stale write, never a newer join's.
        seen = await self._records.presence_holder(tenant, key)
        now = await self._records.get(tenant, key)
        still = now is not None and now.token_hash == record.token_hash
        await self._records.drop_presence(
            tenant, key, record.token_hash, stale=seen if still else None
        )
        await self._records.refresh(updated)
        # Where a presence ends: mail still in the box wakes (MAIL-7, MAIL-16).
        await self._wakes.absent(tenant, key)
        return updated

    # -- read ---------------------------------------------------------------

    async def find(self, tenant: str, namespace: str, name: str) -> Member | None:
        key = await self._records.key_of(tenant, namespace, name)
        if key is None:
            return None
        record = await self._records.get(tenant, key)
        if record is None:
            return None
        (online,) = await self._records.present(tenant, [key])
        (wake,) = await self._records.wakes(tenant, [key])
        return Member(record, online, wake)

    async def key_of(self, tenant: str, namespace: str, name: str) -> str | None:
        """The key of the box at the address, or None: reads only, it mints none."""
        return await self._records.key_of(tenant, namespace, name)

    async def wake_of(
        self, tenant: str, namespace: str, name: str
    ) -> WakeRecord | None:
        """The wake of the box at the address, or None; reads only."""
        key = await self._records.key_of(tenant, namespace, name)
        return None if key is None else await self._records.wake(tenant, key)

    async def wake_boxes(self, tenant: str, *, known: set[str]) -> list[WakeRecord]:
        """The wake records of the tenant's boxes in ``idx:wakes``, newest first,
        except the keys in ``known`` (the members the roster lists): the boxes of
        names nobody holds (MAIL-8). A dead entry reads as nothing."""
        keys = [k for k in await self._records.wake_listing(tenant) if k not in known]
        found = await self._records.wakes(tenant, keys)
        return [w for w in found if w is not None]

    async def box_for(self, tenant: str, namespace: str, name: str) -> str | None:
        """The member key whose box takes mail for ``namespace/name``, or None when
        the name has none (MAIL-4, MAIL-6, MAIL-15). A member's record gives its key,
        online or not. In an ``open`` namespace a well-formed name no configured
        agent or membership tool holds and no member has gets a key with no record,
        living ``mail_ttl`` and renewed by each call; a later join adopts it."""
        if not (re.fullmatch(SLUG, name) and re.fullmatch(SLUG, namespace)):
            return None  # no key is built from what is not a slug
        opened = any(
            e.name == namespace and e.mailbox == "open"
            for e in self._settings.namespaces
        )
        for _ in range(ATTEMPTS):
            key = await self._records.key_of(tenant, namespace, name)
            if key is not None:
                if await self._records.get(tenant, key) is not None:
                    return key
                if not opened:
                    return None
                if await self._records.touch_open(tenant, namespace, name, key):
                    return key
                continue
            if not opened or self._reserved(tenant, namespace, name):
                return None
            fresh = new_id("mbr")
            if await self._records.claim_open(tenant, namespace, name, fresh) == fresh:
                return fresh
        raise StoreConflict("the directory is busy; try again")

    async def would_box(self, tenant: str, namespace: str, name: str) -> bool:
        """Whether ``box_for`` would give the name a box, by reading only: it claims
        nothing, so a card read leaves the store as it was."""
        if not (re.fullmatch(SLUG, name) and re.fullmatch(SLUG, namespace)):
            return False
        key = await self._records.key_of(tenant, namespace, name)
        if key is not None and await self._records.get(tenant, key) is not None:
            return True
        opened = any(
            e.name == namespace and e.mailbox == "open"
            for e in self._settings.namespaces
        )
        return opened and (
            key is not None or not self._reserved(tenant, namespace, name)
        )

    async def roster(self, tenant: str) -> list[Member]:
        """Every member whose record lives, newest first."""
        keys = await self._records.listing(tenant)
        found = await self._records.get_many(tenant, keys)
        live = [r for r in found if r is not None]
        present = await self._records.present(tenant, [r.member_key for r in live])
        wakes = await self._records.wakes(tenant, [r.member_key for r in live])
        return [Member(r, p, w) for r, p, w in zip(live, present, wakes, strict=True)]


def _a_member_id(member_id: str) -> bool:
    """Whether ``member_id`` has a session's shape (MBR-1, MBR-24): anything else is
    no member, and never reaches the store."""
    try:
        Members.harness_of(member_id)
    except InvalidRequest:
        return False
    return len(member_id) <= MAX_MEMBER_ID and not (
        has_control(member_id) or any(c.isspace() for c in member_id)
    )


def _keeps(name: str, title: str, key: str) -> bool:
    """Whether a session named ``name`` keeps it with ``title`` (MBR-1): a title
    with no slug names nothing, and a name the title derives, its suffixed ones
    included, is already the title's."""
    return not slug_of(title) or name in Members._derived(title, None, "", key)


def _chain(first: list[str], rest: Iterator[str]) -> Iterator[str]:
    yield from first
    yield from rest
