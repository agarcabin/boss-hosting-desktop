"""Live personnel-dashboard lease. No disk cache or network replay."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import threading
import time
import uuid

from operation_counts import OperationSession
from platform_client import PlatformClientError

HEARTBEAT_INTERVAL = 15


@dataclass(frozen=True)
class Lease:
    source: OperationSession
    revision: int
    session_id: str

    def fields(self):
        return {"revision": self.revision, "session_id": self.session_id}


@dataclass(frozen=True)
class SnapshotIntent:
    lease: Lease
    sequence: int


@dataclass(frozen=True)
class ActivationGuard:
    source: OperationSession
    revision: int
    # A failed heartbeat or a conservative local deadline can leave our lease alive remotely.
    previous_session_id: str | None = None
    wait_for_expiry: bool = False

    def permits(self, state):
        return (state.get("revision") == self.revision and "session_id" in state
                and state["session_id"] in (None, self.previous_session_id))


class CurrentPerformancePublisher:
    def __init__(self, client, observe, on_change=None, clock=time.monotonic):
        self.client = client
        self.observe = observe
        self.clock = clock
        self.on_change = on_change
        self.lock = threading.RLock()
        self.lease: Lease | None = None
        self.blocked = None
        self.retry_at = 0.0
        self.next_heartbeat = 0.0
        self.expires_at = 0.0
        self.heartbeat_seq = 0
        self.snapshot_seq = 0
        self.interruption_count = 0
        self.uncertain_activation = None
        self.last_observation = None

    def _request(self, person, method, path, body=None):
        return self.client.current_performance_request(person, method, path, body)

    def _set_lease(self, lease):
        if lease != self.lease:
            self.lease = lease
            if self.on_change:
                self.on_change()

    def _conflict(self, source, owned_revision=None):
        self.interruption_count += 1
        self._set_lease(None)
        self.blocked = source
        if owned_revision is not None:
            # An expired lease can be reacquired as a fresh intent. A newer explicit
            # transition (including another device's disconnect) must win permanently.
            self.uncertain_activation = ActivationGuard(source, owned_revision)
            self.blocked = None

    def _lost_contact(self, lease):
        self.interruption_count += 1
        self.uncertain_activation = ActivationGuard(lease.source, lease.revision, lease.session_id)
        self.retry_at = self.clock() + HEARTBEAT_INTERVAL
        self._set_lease(None)

    def awaiting_activation(self, source):
        with self.lock:
            guard = self.uncertain_activation
            return self.lease is None and (self.blocked == source or (guard is not None and guard.source == source))

    def disconnect(self):
        with self.lock:
            lease = self.lease
            guard = self.uncertain_activation
            if lease is None and guard and guard.previous_session_id is not None:
                # The old fence can retire our remote lease even though all its snapshots are invalid.
                lease = Lease(guard.source, guard.revision, guard.previous_session_id)
                self.uncertain_activation = None
            self._set_lease(None)
            if lease is not None:
                self.blocked = lease.source
                try:
                    retired = self._request(lease.source.person, "PUT", "state", {
                        "expected_revision": lease.revision, "request_id": uuid.uuid4().hex,
                        "state": "disconnected",
                    })
                    if type(retired.get("revision")) is int and retired["revision"] > lease.revision:
                        self.uncertain_activation = ActivationGuard(lease.source, retired["revision"])
                        self.blocked = None
                except PlatformClientError:
                    pass  # Credential change, competing writer or offline. The server also expires the lease.

    @contextmanager
    def changing_person(self):
        # Release using the old credentials before the platform selects a new principal.
        with self.lock:
            self.disconnect()
            yield

    def expire_lease(self) -> None:
        if self.lease is None or self.clock() < self.expires_at:
            return
        with self.lock:
            lease = self.lease
            if lease is not None and self.clock() >= self.expires_at:
                self.interruption_count += 1
                self.uncertain_activation = ActivationGuard(
                    lease.source, lease.revision, lease.session_id, wait_for_expiry=True,
                )
                self._set_lease(None)

    def can_skip_presence_probe(self, person, generation):
        """Skip one non-transactional observation, never renew from stale identity."""
        with self.lock:
            lease = self.lease
            now = self.clock()
            return bool(lease and generation is not None and person[0]
                        and lease.source == OperationSession(person, generation)
                        and now < self.next_heartbeat and now + 5 < self.expires_at)

    def maintain(self, expected=None) -> Lease | None:
        with self.lock:
            source = self.observe()
            if expected is not None and source != expected:
                return None
            if source != self.last_observation:
                self.last_observation = source
                self.retry_at = 0.0
            if source is None:
                self.disconnect()
                self.blocked = None
                return None
            now = self.clock()
            self.expire_lease()
            if self.clock() < self.retry_at:
                return None
            if source == self.blocked:
                return None
            self.blocked = None
            lease = self.lease
            activating = False
            try:
                if lease is None or lease.source != source:
                    if lease and lease.source.person == source.person:
                        revision = lease.revision
                    else:
                        state = self._request(source.person, "GET", "state")
                        revision = state.get("revision")
                        uncertain = self.uncertain_activation
                        if uncertain and source == uncertain.source:
                            if not uncertain.permits(state):
                                self.blocked = source
                                return None
                            if uncertain.wait_for_expiry and state["session_id"] is not None:
                                self.retry_at = self.clock() + HEARTBEAT_INTERVAL
                                return None
                    if type(revision) is not int or revision < 0 or self.observe() != source:
                        return None
                    activating = True
                    accepted = self._request(source.person, "PUT", "state", {
                        "expected_revision": revision, "request_id": uuid.uuid4().hex, "state": "active",
                    })
                    fence, sid = accepted.get("revision"), accepted.get("session_id")
                    if type(fence) is not int or fence <= revision or not isinstance(sid, str) or not sid:
                        self._set_lease(None)
                        self.uncertain_activation = ActivationGuard(source, revision)
                        return None
                    self.uncertain_activation = None
                    self._set_lease(Lease(source, fence, sid))
                    self.heartbeat_seq = self.snapshot_seq = 0
                    self.next_heartbeat = now + HEARTBEAT_INTERVAL
                    self.expires_at = now + 45
                elif self.clock() >= self.next_heartbeat:
                    self.heartbeat_seq += 1
                    receipt = self._request(source.person, "POST", "heartbeat", {
                        **lease.fields(), "heartbeat_seq": self.heartbeat_seq,
                    })
                    if receipt.get("applied") is not True:
                        self._lost_contact(lease)
                        return None
                    self.next_heartbeat = now + HEARTBEAT_INTERVAL
                    self.expires_at = now + 45
                else:
                    return lease
                if self.observe() != source:
                    self.disconnect()
                    return None
                return self.lease
            except PlatformClientError as exc:
                if activating:
                    self.uncertain_activation = ActivationGuard(source, revision)
                    self._set_lease(None)
                self.retry_at = self.clock() + HEARTBEAT_INTERVAL
                if exc.status_code == 409:
                    self._conflict(source, lease.revision if lease and not activating else None)
                elif not activating and lease is not None and lease.source == source:
                    self._lost_contact(lease)
                return None

    def start_snapshot(self, source):
        with self.lock:
            lease = self.maintain(expected=source)
            if lease is None:
                return None
            self.snapshot_seq += 1
            return SnapshotIntent(lease, self.snapshot_seq)

    def accepts(self, intent):
        with self.lock:
            return (intent is not None and intent.lease == self.lease and intent.sequence == self.snapshot_seq
                    and self.clock() < self.expires_at)

    def publish(self, intent: SnapshotIntent | None, day, metrics):
        return self.publish_result(intent, day, metrics) == "applied"

    def publish_result(self, intent: SnapshotIntent | None, day, metrics):
        with self.lock:
            if not self.accepts(intent):
                return "unavailable"
            lease = intent.lease
            if self.observe() != lease.source:
                self.disconnect()
                return "unavailable"
            if not self.accepts(intent):
                return "unavailable"
            try:
                receipt = self._request(lease.source.person, "POST", "snapshot", {
                    **lease.fields(), "snapshot_seq": intent.sequence, "stat_date": day, "metrics": metrics,
                })
                if self.observe() != lease.source:
                    self.disconnect()
                    return "unavailable"
                if not self.accepts(intent):
                    return "unavailable"
                if receipt.get("applied") is True:
                    return "applied"
                if receipt.get("applied") is False:
                    return "not_applied"
                return "unconfirmed"
            except PlatformClientError as exc:
                if exc.status_code == 409:
                    self._conflict(lease.source, lease.revision)
                elif exc.retryable:
                    self._lost_contact(lease)
                return "unconfirmed"
