"""Locked credential-pool administration and target resolution."""
from __future__ import annotations

import math
import time
from dataclasses import replace
from typing import Any, Optional, Tuple, TYPE_CHECKING

if TYPE_CHECKING:
    from agent.credential_pool import CredentialPool, PooledCredential

_UNSET = object()


def _cleared_status_copy(entry: PooledCredential) -> PooledCredential:
    from agent.credential_pool import _CLEAR_STATUS
    from agent.credential_pool_health import cleared_circuit_extra

    # The reset marker lets a live pool in another process tell "reset after my cooldown" from
    # "never had a status" — both read as bare None on disk (#89415).
    return replace(entry, **_CLEAR_STATUS, model_cooldowns=None, model_cooldown_kinds=None,
                   status_cleared_at=time.time(),
                   extra=cleared_circuit_extra(entry.extra))


class CredentialNotSavedError(RuntimeError):
    """``add_entry`` wrote the pool but the store does not hold the new row."""


class CredentialPoolAdminMixin:
    def reset_status(self, credential_id: str) -> Optional[PooledCredential]:
        """Clear only the target's local error state, preserving sibling cooldowns."""
        from agent.credential_pool_admission import entry_quota_group, get_pool_admission

        with self._lock:
            entry = self._find(lambda e: e.id == credential_id)
            if entry is None:
                return None
            if isinstance(probes := getattr(self, "_half_open_probes", None), dict):
                probes.pop(credential_id, None)
            get_pool_admission(self).clear(credential_id, quota_group=entry_quota_group(entry))
            cleared = _cleared_status_copy(entry)
            self._replace_entry(entry, cleared)
            self._persist(status_cleared_ids=[cleared.id])
            return cleared

    def set_extra(self: CredentialPool, credential_id: str, **values: Any) -> Optional[PooledCredential]:
        """Merge ``values`` into the target's ``extra`` and persist; None when no row has that id."""
        with self._lock:
            entry = self._find(lambda e: e.id == credential_id)
            if entry is None:
                return None
            updated = replace(entry, extra={**entry.extra, **values})
            self._replace_entry(entry, updated)
            self._persist()
            return updated

    def set_weight(self: CredentialPool, credential_id: str, weight: int) -> Optional[PooledCredential]:
        """Set selection load-balancing weight in ``[1, 100]`` for a pooled credential and persist."""
        from agent.credential_pool_health import MAX_CREDENTIAL_WEIGHT, MIN_CREDENTIAL_WEIGHT

        w = int(weight)
        if w < MIN_CREDENTIAL_WEIGHT or w > MAX_CREDENTIAL_WEIGHT:
            raise ValueError(f"Weight must be between {MIN_CREDENTIAL_WEIGHT} and {MAX_CREDENTIAL_WEIGHT} (got {weight}).")
        return self.set_extra(credential_id, weight=w, weight_updated_at=time.time())

    def set_limits(
        self: CredentialPool,
        credential_id: str,
        *,
        quota_group: Any = _UNSET,
        rpm_limit: Any = _UNSET,
        tpm_limit: Any = _UNSET,
        daily_budget_usd: Any = _UNSET,
        clear: bool = False,
    ) -> Optional[PooledCredential]:
        """Configure or clear quota_group, RPM, TPM, and daily budget limits and persist."""
        from agent.credential_pool_admission import ADMISSION_CONFIG_KEYS, normalize_quota_group

        updates: dict[str, Any] = {}
        removals: set[str] = (set(ADMISSION_CONFIG_KEYS) - {"limits_updated_at"}) if clear else set()
        if quota_group is not _UNSET:
            norm_group = normalize_quota_group(quota_group)
            if norm_group is None:
                removals.add("quota_group")
            else:
                updates["quota_group"] = norm_group
                removals.discard("quota_group")
        for key, raw in (("rpm_limit", rpm_limit), ("tpm_limit", tpm_limit)):
            if raw is _UNSET:
                continue
            if raw is None:
                removals.add(key)
                continue
            if isinstance(raw, bool):
                raise ValueError(f"Invalid {key}: {raw!r}")
            val = int(raw)
            if val <= 0:
                removals.add(key)
            else:
                updates[key] = val
                removals.discard(key)
        if daily_budget_usd is not _UNSET:
            if daily_budget_usd is None:
                removals.add("daily_budget_usd")
            elif isinstance(daily_budget_usd, bool):
                raise ValueError(f"Invalid daily_budget_usd: {daily_budget_usd!r}")
            else:
                bud = float(daily_budget_usd)
                if not math.isfinite(bud):
                    raise ValueError(f"Invalid daily_budget_usd: {daily_budget_usd!r}")
                if bud <= 0.0:
                    removals.add("daily_budget_usd")
                else:
                    updates["daily_budget_usd"] = round(bud, 6)
                    removals.discard("daily_budget_usd")

        with self._lock:
            entry = self._find(lambda e: e.id == credential_id)
            if entry is None:
                return None
            new_extra = {k: v for k, v in entry.extra.items() if k not in removals}
            new_extra.update(updates)
            new_extra["limits_updated_at"] = time.time()
            updated = replace(entry, extra=new_extra)
            self._replace_entry(entry, updated)
            self._persist()
            return updated

    def reset_statuses(self) -> int:
        """Clear exhaustion state on every entry. Returns how many were cleared.

        ``failure_reason`` lives in ``extra``, not a dataclass field, so it is
        stripped explicitly. The persist declares the cleared ids because the
        disk-recency merge reads a cleared ``last_status_at`` (None -> epoch 0)
        as a stale snapshot and would copy a still-binding cooldown back.
        """
        from agent.credential_pool_admission import get_pool_admission
        from agent.credential_pool_health import has_circuit_failure_state

        with self._lock:
            get_pool_admission(self).clear()
            stale = [
                e for e in self._entries
                if e.last_status or e.last_status_at or e.last_error_code or e.failure_reason
                or e.model_cooldowns or has_circuit_failure_state(e)
            ]
            if stale:
                stale_ids = {e.id for e in stale}
                if isinstance(probes := getattr(self, "_half_open_probes", None), dict):
                    for cid in stale_ids:
                        probes.pop(cid, None)
                self._entries = [
                    _cleared_status_copy(e) if e.id in stale_ids else e
                    for e in self._entries
                ]
                self._persist(status_cleared_ids=list(stale_ids))
            return len(stale)

    def remove_index(self, index: int) -> Optional[PooledCredential]:
        with self._lock:
            if index < 1 or index > len(self._entries):
                return None
            removed = self._entries.pop(index - 1)
            self._entries = [replace(e, priority=p) for p, e in enumerate(self._entries)]
            self._persist(removed_ids=[removed.id], preserve_disk_order=False)
            if self._current_id == removed.id:
                self._current_id = None
            return removed

    def move_entry(self, credential_id: str, priority: int) -> Optional[PooledCredential]:
        """Place an entry at a clamped zero-based position and persist contiguous priorities."""
        from agent.credential_pool import _normalize_pool_priorities

        with self._lock:
            entry = self._find(lambda e: e.id == credential_id)
            if entry is None:
                return None
            others = [e for e in self._entries if e.id != credential_id]
            others.insert(max(0, min(int(priority), len(others))), entry)
            entries = [replace(e, priority=p) for p, e in enumerate(others)]
            # Apply load-time ordering now so the reported position survives reload.
            _normalize_pool_priorities(self.provider, entries)
            self._entries = sorted(entries, key=lambda e: e.priority)
            self._persist(preserve_disk_order=False)
            return self._find(lambda e: e.id == credential_id)

    def resolve_target(self, target: Any) -> tuple[Optional[int], Optional[PooledCredential], Optional[str]]:
        """Resolve a CLI target: exact entry id, then 1-based index for pure-digit
        strings, then a unique exact label. Returns (index, entry, error)."""
        raw = str(target or "").strip()
        if not raw:
            return None, None, "No credential target provided."

        with self._lock:
            for idx, entry in enumerate(self._entries, start=1):
                if entry.id == raw:
                    return idx, entry, None

            label_matches = [
                (idx, entry)
                for idx, entry in enumerate(self._entries, start=1)
                if str(entry.label or "").strip().lower() == raw.lower()
            ]

            # A pure-digit target is an index, never a label: otherwise a numeric
            # label silently shadows the numbered position a destructive command
            # shows in `auth list`, and duplicated numeric labels made the
            # ambiguous-label advice ("use the numeric index") unreachable.
            # isdecimal() admits only strings int() can parse; isdigit() would
            # also admit codepoints like superscript '2' which raise here.
            if raw.isdecimal():
                try:
                    index = int(raw)
                except ValueError:
                    # Beyond int()'s str-digit cap; it can never be an index,
                    # so let the label rules below decide.
                    index = None
                if index is not None:
                    if 1 <= index <= len(self._entries):
                        return index, self._entries[index - 1], None
                    if label_matches:
                        return None, None, (
                            f'No credential #{index}. A credential is labelled "{raw}"; '
                            "a digit target always means the numbered position, "
                            "so address it by entry id (see `hermes auth list`).")
                    return None, None, f"No credential #{index}."

            if len(label_matches) == 1:
                return label_matches[0][0], label_matches[0][1], None
            if len(label_matches) > 1:
                return None, None, f'Ambiguous credential label "{raw}". Use the numeric index or entry id instead.'
            return None, None, f'No credential matching "{raw}".'

    def add_entry(self, entry: PooledCredential) -> PooledCredential:
        from agent.credential_pool import (
            _borrowed_single_use_pool_root, _next_priority, _profile_owns_pool_provider,
            write_credential_pool,
        )
        from hermes_cli import auth as auth_mod
        from hermes_cli.auth_oauth_grants import uses_single_use_refresh_grants

        with self._lock:
            entry = replace(entry, priority=_next_priority(self._entries))
            self._entries.append(entry)
            borrowed_ids = self._borrowed_root_ids
            # Decided now, not from load_pool()'s snapshot: a profile with no
            # rows of its own borrows from root even when root has none, and
            # ``_persist`` would send the new row to the update-only root merge,
            # which drops it (#103694).
            profile_borrows = (
                uses_single_use_refresh_grants(self.provider)
                and not _profile_owns_pool_provider(self.provider)
                and _borrowed_single_use_pool_root() is not None
            )
            if borrowed_ids or profile_borrows:
                # ``hermes -p <profile> auth add <single-use provider>``: a fresh
                # login inside the profile is the profile's OWN credential, so
                # it goes to the profile store, never to root. Only that row is
                # written: the rest of this pool is root's (its rows, or its
                # ``providers.<id>`` login seeded through the fallback), and a
                # copy would fork that single-use refresh token (#100339). Rows
                # the profile seeds from its own sources come back on the next
                # load. Once the profile owns rows, the root fallback for this
                # provider is shadowed.
                self._entries = [entry]
                written = write_credential_pool(
                    self.provider, [entry.to_dict()],
                    token_bases=self._persisted_token_pairs,
                )
                self._persisted_token_pairs = auth_mod._token_pairs_by_id(written)
                self._borrowed_root_ids = set()
            else:
                self._persist()
            # Callers print "Added" on return; a row the store did not keep
            # must fail loudly instead.
            if not any(isinstance(row, dict) and row.get("id") == entry.id
                       for row in auth_mod.read_credential_pool(self.provider)):
                self._entries = [e for e in self._entries if e.id != entry.id]
                raise CredentialNotSavedError(
                    f"The {self.provider} credential was not saved: {auth_mod._auth_file_path()} "
                    f"does not contain it after the write, so nothing was added. Check that the file "
                    f"is writable, then run the command again."
                )
            return entry
