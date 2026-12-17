"""Live personnel-dashboard lease. No disk cache or network replay."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import threading
import time
import uuid

from operation_counts import OperationSession
from platform_client import PlatformClientError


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
        self._set_lease(None)
        self.blocked = source
        if owned_revision is not None:
            # An expired lease can be reacquired as a fresh intent. A newer explicit
            # transition (including another device's disconnect) must win permanently.
            self.uncertain_activation = (source, owned_revision)
            self.blocked = None

    def disconnect(self):
        with self.lock:
            lease = self.lease
            self._set_lease(None)
            if lease is not None:
                self.blocked = lease.source
                try:
                    retired = self._request(lease.source.person, "PUT", "state", {
                        "expected_revision": lease.revision, "request_id": uuid.uuid4().hex,
                        "state": "disconnected",
                    })
                    if type(retired.get("revision")) is int and retired["revision"] > lease.revision:
                        self.uncertain_activation = (lease.source, retired["revision"])
                        self.blocked = None
                except PlatformClientError:
                    pass  # Credential change, competing writer or offline. The server also expires the lease.

    @contextmanager
    def changing_person(self):
        # Release using the old credentials before the platform selects a new principal.
        with self.lock:
            self.disconnect()
            yield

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
            if self.lease and now >= self.expires_at:
                self.uncertain_activation = (self.lease.source, self.lease.revision)
                self._set_lease(None)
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
                        if uncertain and source == uncertain[0] and (
                            revision != uncertain[1] or state.get("session_id") is not None
                        ):
                            self.blocked = source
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
                        self.uncertain_activation = (source, revision)
                        return None
                    self.uncertain_activation = None
                    self._set_lease(Lease(source, fence, sid))
                    self.heartbeat_seq = self.snapshot_seq = 0
                    self.next_heartbeat = now + 15
                    self.expires_at = now + 45
                elif self.clock() >= self.next_heartbeat:
                    self.heartbeat_seq += 1
                    self._request(source.person, "POST", "heartbeat", {
                        **lease.fields(), "heartbeat_seq": self.heartbeat_seq,
                    })
                    self.next_heartbeat = now + 15
                    self.expires_at = now + 45
                else:
                    return lease
                if self.observe() != source:
                    self.disconnect()
                    return None
                return self.lease
            except PlatformClientError as exc:
                if activating:
                    self.uncertain_activation = (source, revision)
                    self._set_lease(None)
                self.retry_at = self.clock() + 15
                if exc.status_code == 409:
                    self._conflict(source, lease.revision if lease and not activating else None)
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
        with self.lock:
            if not self.accepts(intent):
                return False
            lease = intent.lease
            if self.observe() != lease.source:
                return False
            try:
                self._request(lease.source.person, "POST", "snapshot", {
                    **lease.fields(), "snapshot_seq": intent.sequence, "stat_date": day, "metrics": metrics,
                })
                return True
            except PlatformClientError as exc:
                if exc.status_code == 409:
                    self._conflict(lease.source, lease.revision)
                return False
