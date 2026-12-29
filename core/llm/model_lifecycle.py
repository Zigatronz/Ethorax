from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Iterator, Optional, Tuple
from dataclasses import dataclass, field
from enum import Enum
import logging


ModelKey = Tuple[str, int, str]


class ModelLifecycleState(str, Enum):
    """Runtime state of one configured Ollama model identity."""

    UNLOADED = "unloaded"
    LOADING = "loading"
    READY = "ready"
    UNLOADING = "unloading"
    FAILED = "failed"


@dataclass
class ModelLifecycleRecord:
    """Thread-safe registry-owned lifecycle information."""

    state: ModelLifecycleState = ModelLifecycleState.UNLOADED
    error: Optional[str] = None
    updated_at: float = field(default_factory=time.monotonic)

@dataclass(frozen=True)
class ModelLifecycleTransition:
    """Identifies the owner of one model lifecycle transition."""

    key: ModelKey
    generation: int
    operation: str
    previous_state: ModelLifecycleState
    previous_error: Optional[str]


_lifecycle_logger = logging.getLogger("Ethorax.ModelLifecycle")


class ModelRequestLease:
    """Idempotent ownership token for one active model request."""

    def __init__(
        self,
        registry: "ModelRequestRegistry",
        key: ModelKey,
    ) -> None:
        self._registry = registry
        self.key = key
        self._release_lock = threading.Lock()
        self._released = False

    @property
    def released(self) -> bool:
        with self._release_lock:
            return self._released

    def release(self) -> None:
        """Release this lease exactly once."""
        with self._release_lock:
            if self._released:
                return

            self._registry.release(self.key)
            self._released = True

    def __enter__(self) -> "ModelRequestLease":
        if self.released:
            raise RuntimeError("Cannot enter an already released model lease.")
        return self

    def __exit__(
        self,
        exc_type: object,
        exc_value: object,
        traceback: object,
    ) -> None:
        self.release()


class ModelRequestRegistry:
    """Coordinates active Ollama requests against model unload operations."""

    def __init__(self) -> None:
        self._condition = threading.Condition(threading.RLock())
        self._active_requests: dict[ModelKey, int] = {}
        self._unloading_models: set[ModelKey] = set()
        self._lifecycle_records: dict[ModelKey, ModelLifecycleRecord] = {}
        self._transitions: dict[ModelKey, ModelLifecycleTransition] = {}
        self._transition_generations: dict[ModelKey, int] = {}
        self._legacy_load_transitions: dict[ModelKey, ModelLifecycleTransition] = {}
        self._legacy_unload_transitions: dict[ModelKey, ModelLifecycleTransition] = {}

    @staticmethod
    def _make_key(host: str, port: int, model: str) -> ModelKey:
        clean_host = str(host).strip().lower()
        clean_model = str(model).strip()

        if not clean_host:
            raise ValueError("Ollama host cannot be empty.")
        if not 1 <= int(port) <= 65535:
            raise ValueError("Ollama port is outside the valid range.")
        if not clean_model:
            raise ValueError("Ollama model name cannot be empty.")

        return clean_host, int(port), clean_model

    def make_key(
        self,
        host: str,
        port: int,
        model: str,
    ) -> ModelKey:
        """Return the canonical identity used by lifecycle consumers."""
        return self._make_key(host, port, model)

    def _get_or_create_record(self, key: ModelKey) -> ModelLifecycleRecord:
        """Return a lifecycle record while the registry lock is held."""
        record = self._lifecycle_records.get(key)
        if record is None:
            record = ModelLifecycleRecord()
            self._lifecycle_records[key] = record
        return record

    @staticmethod
    def _validate_timeout(timeout: Optional[float], operation: str) -> None:
        if timeout is not None and timeout < 0:
            raise ValueError(f"{operation} timeout cannot be negative.")

    def get_state(
        self,
        host: str,
        port: int,
        model: str,
    ) -> ModelLifecycleState:
        """Return the currently recorded lifecycle state."""
        key = self._make_key(host, port, model)
        with self._condition:
            return self._get_or_create_record(key).state

    def get_error(
        self,
        host: str,
        port: int,
        model: str,
    ) -> Optional[str]:
        """Return the most recently recorded lifecycle error."""
        key = self._make_key(host, port, model)
        with self._condition:
            return self._get_or_create_record(key).error

    def begin_load_transition(
        self,
        host: str,
        port: int,
        model: str,
        timeout: Optional[float] = None,
    ) -> Optional[ModelLifecycleTransition]:
        """Claim exclusive ownership of a model initialization.

        Returns None when the model is already ready or another load owns it.
        A load waits for an active unload to finish.
        """
        key = self._make_key(host, port, model)
        self._validate_timeout(timeout, "Model loading")
        deadline = None if timeout is None else time.monotonic() + timeout

        with self._condition:
            while True:
                current = self._transitions.get(key)

                if current is not None:
                    if current.operation == "load":
                        return None

                    if deadline is None:
                        self._condition.wait()
                        continue

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(
                            f"Timed out waiting to load model '{key[2]}'."
                        )
                    self._condition.wait(remaining)
                    continue

                record = self._get_or_create_record(key)

                if record.state == ModelLifecycleState.READY:
                    return None

                if record.state == ModelLifecycleState.LOADING:
                    return None

                generation = self._transition_generations.get(key, 0) + 1
                self._transition_generations[key] = generation

                token = ModelLifecycleTransition(
                    key=key,
                    generation=generation,
                    operation="load",
                    previous_state=record.state,
                    previous_error=record.error,
                )

                self._transitions[key] = token
                record.state = ModelLifecycleState.LOADING
                record.error = None
                record.updated_at = time.monotonic()
                self._condition.notify_all()

                _lifecycle_logger.info(
                    "Model transition claimed: model=%s operation=load generation=%d",
                    key[2],
                    generation,
                )
                return token

    def complete_load_transition(
        self,
        token: ModelLifecycleTransition,
        success: bool,
        error: str = "",
    ) -> None:
        """Complete a load only if the supplied token still owns it."""
        with self._condition:
            current = self._transitions.get(token.key)

            if current != token or token.operation != "load":
                raise RuntimeError(
                    "Cannot complete model load: transition ownership was lost."
                )

            record = self._get_or_create_record(token.key)

            if success:
                record.state = ModelLifecycleState.READY
                record.error = None
            else:
                record.state = ModelLifecycleState.FAILED
                record.error = (
                    str(error).strip()
                    or "Unknown model initialization error."
                )

            record.updated_at = time.monotonic()
            self._transitions.pop(token.key)
            self._condition.notify_all()

            _lifecycle_logger.info(
                "Model transition completed: model=%s operation=load "
                "state=%s generation=%d",
                token.key[2],
                record.state.value,
                token.generation,
            )

    def begin_unload_transition(
        self,
        host: str,
        port: int,
        model: str,
        timeout: Optional[float] = None,
    ) -> Optional[ModelLifecycleTransition]:
        """Block new requests and claim exclusive unload ownership.

        Existing requests are allowed to finish before ownership is returned.
        A concurrent unload receives None. An unload waits for a load to finish.
        """
        key = self._make_key(host, port, model)
        self._validate_timeout(timeout, "Model unloading")
        deadline = None if timeout is None else time.monotonic() + timeout

        with self._condition:
            while True:
                current = self._transitions.get(key)

                if current is not None:
                    if current.operation == "unload":
                        return None

                    if deadline is None:
                        self._condition.wait()
                        continue

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return None

                    self._condition.wait(remaining)
                    continue

                record = self._get_or_create_record(key)

                generation = self._transition_generations.get(key, 0) + 1
                self._transition_generations[key] = generation

                token = ModelLifecycleTransition(
                    key=key,
                    generation=generation,
                    operation="unload",
                    previous_state=record.state,
                    previous_error=record.error,
                )

                self._transitions[key] = token
                self._unloading_models.add(key)
                record.state = ModelLifecycleState.UNLOADING
                record.updated_at = time.monotonic()
                self._condition.notify_all()

                _lifecycle_logger.info(
                    "Model transition claimed: model=%s operation=unload generation=%d",
                    key[2],
                    generation,
                )

                while self._active_requests.get(key, 0) > 0:
                    if deadline is None:
                        self._condition.wait()
                        continue

                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        self._restore_unload_transition_locked(token)
                        return None

                    self._condition.wait(remaining)

                return token

    def _restore_unload_transition_locked(
        self,
        token: ModelLifecycleTransition,
    ) -> None:
        """Restore an unload transition while the registry lock is held."""
        current = self._transitions.get(token.key)

        if current != token:
            raise RuntimeError(
                "Cannot restore model unload: transition ownership was lost."
            )

        record = self._get_or_create_record(token.key)
        record.state = token.previous_state
        record.error = token.previous_error
        record.updated_at = time.monotonic()

        self._transitions.pop(token.key)
        self._unloading_models.discard(token.key)
        self._condition.notify_all()

    def complete_unload_transition(
        self,
        token: ModelLifecycleTransition,
        success: bool,
        error: str = "",
    ) -> None:
        """Complete unload ownership without allowing stale workers to commit."""
        with self._condition:
            current = self._transitions.get(token.key)

            if current != token or token.operation != "unload":
                raise RuntimeError(
                    "Cannot complete model unload: transition ownership was lost."
                )

            record = self._get_or_create_record(token.key)

            if success:
                record.state = ModelLifecycleState.UNLOADED
                record.error = None
            else:
                record.state = token.previous_state
                record.error = token.previous_error

                _lifecycle_logger.warning(
                    "Model unload failed; previous state restored: "
                    "model=%s error=%s",
                    token.key[2],
                    str(error).strip() or "Unknown unload error.",
                )

            record.updated_at = time.monotonic()
            self._transitions.pop(token.key)
            self._unloading_models.discard(token.key)
            self._condition.notify_all()

            _lifecycle_logger.info(
                "Model transition completed: model=%s operation=unload "
                "state=%s generation=%d",
                token.key[2],
                record.state.value,
                token.generation,
            )

    def begin_loading(
        self,
        host: str,
        port: int,
        model: str,
        timeout: Optional[float] = None,
    ) -> bool:
        """Compatibility API for callers using begin_loading/mark_ready."""
        token = self.begin_load_transition(
            host,
            port,
            model,
            timeout=timeout,
        )

        if token is None:
            return False

        with self._condition:
            self._legacy_load_transitions[token.key] = token

        return True

    def mark_ready(
        self,
        host: str,
        port: int,
        model: str,
    ) -> None:
        """Compatibility API completing a previously claimed load."""
        key = self._make_key(host, port, model)

        with self._condition:
            token = self._legacy_load_transitions.get(key)
            record = self._get_or_create_record(key)

            if token is None:
                if record.state == ModelLifecycleState.READY:
                    return
                raise RuntimeError(
                    f"Cannot mark model '{key[2]}' ready without load ownership."
                )

        self.complete_load_transition(token, success=True)

        with self._condition:
            self._legacy_load_transitions.pop(key, None)

    def mark_failed(
        self,
        host: str,
        port: int,
        model: str,
        error: str,
    ) -> None:
        """Compatibility API completing a previously claimed load as failed."""
        key = self._make_key(host, port, model)

        with self._condition:
            token = self._legacy_load_transitions.get(key)

        if token is None:
            raise RuntimeError(
                f"Cannot mark model '{key[2]}' failed without load ownership."
            )

        self.complete_load_transition(
            token,
            success=False,
            error=error,
        )

        with self._condition:
            self._legacy_load_transitions.pop(key, None)

    def wait_until_ready(
        self,
        host: str,
        port: int,
        model: str,
        timeout: Optional[float] = None,
    ) -> None:
        """Wait until initialization succeeds or fails.

        This method does not initiate initialization.
        """
        key = self._make_key(host, port, model)
        self._validate_timeout(timeout, "Readiness")
        deadline = None if timeout is None else time.monotonic() + timeout

        with self._condition:
            while True:
                record = self._get_or_create_record(key)

                if (
                    record.state == ModelLifecycleState.READY
                    and key not in self._unloading_models
                ):
                    return

                if record.state == ModelLifecycleState.FAILED:
                    raise RuntimeError(
                        f"Model '{key[2]}' initialization failed: "
                        f"{record.error or 'Unknown error.'}"
                    )

                if deadline is None:
                    self._condition.wait()
                    continue

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Timed out waiting for model '{key[2]}' readiness "
                        f"(state={record.state.value})."
                    )

                self._condition.wait(remaining)

    def acquire_request(
        self,
        host: str,
        port: int,
        model: str,
        timeout: Optional[float] = None,
    ) -> ModelRequestLease:
        """Acquire a lease only after the model is confirmed ready.

        The readiness check and active-count increment are atomic relative
        to unload registration.
        """
        key = self._make_key(host, port, model)
        self._validate_timeout(timeout, "Request acquisition")
        deadline = None if timeout is None else time.monotonic() + timeout

        with self._condition:
            while True:
                record = self._get_or_create_record(key)

                if record.state == ModelLifecycleState.FAILED:
                    raise RuntimeError(
                        f"Model '{key[2]}' is not ready: "
                        f"{record.error or 'Initialization failed.'}"
                    )

                if (
                    record.state == ModelLifecycleState.READY
                    and key not in self._unloading_models
                ):
                    self._active_requests[key] = (
                        self._active_requests.get(key, 0) + 1
                    )
                    active = self._active_requests[key]

                    _lifecycle_logger.debug(
                        "Request lease acquired: model=%s active=%d",
                        key[2],
                        active,
                    )
                    return ModelRequestLease(self, key)

                if deadline is None:
                    self._condition.wait()
                    continue

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Timed out acquiring ready model '{key[2]}' "
                        f"(state={record.state.value})."
                    )

                self._condition.wait(remaining)

    def acquire(
        self,
        host: str,
        port: int,
        model: str,
        timeout: Optional[float] = None,
    ) -> ModelKey:
        """Wait for model availability, then register an active request.

        An optional timeout bounds waiting while an unload is in progress.
        """
        key = self._make_key(host, port, model)

        if timeout is not None and timeout < 0:
            raise ValueError("Request acquisition timeout cannot be negative.")

        deadline = None if timeout is None else time.monotonic() + timeout

        with self._condition:
            while key in self._unloading_models:
                if deadline is None:
                    self._condition.wait()
                    continue

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Timed out waiting for Ollama model '{key[2]}' "
                        "to become available."
                    )

                self._condition.wait(remaining)

            self._active_requests[key] = self._active_requests.get(key, 0) + 1

        return key

    def release(self, key: ModelKey) -> None:
        """Release one active request and notify unload waiters."""
        with self._condition:
            active = self._active_requests.get(key, 0)

            if active <= 0:
                raise RuntimeError("Cannot release an unregistered model request.")

            if active == 1:
                self._active_requests.pop(key, None)
            else:
                self._active_requests[key] = active - 1

            self._condition.notify_all()

    def begin_unload(
        self,
        host: str,
        port: int,
        model: str,
        timeout: Optional[float] = None,
    ) -> bool:
        """Compatibility API paired with end_unload()."""
        key = self._make_key(host, port, model)

        token = self.begin_unload_transition(
            host,
            port,
            model,
            timeout=timeout,
        )

        if token is None:
            return False

        with self._condition:
            self._legacy_unload_transitions[key] = token

        return True

    def end_unload(self, host: str, port: int, model: str) -> None:
        """Compatibility API; releases the unload gate without claiming success.

        Legacy callers do not report whether the Ollama unload request succeeded.
        Therefore this method restores the previous state instead of assuming
        that the model is unloaded.
        """
        key = self._make_key(host, port, model)

        with self._condition:
            token = self._legacy_unload_transitions.get(key)

        if token is None:
            raise RuntimeError(
                "No legacy unload operation is registered for this model."
            )

        self.complete_unload_transition(
            token,
            success=False,
            error="Legacy unload completion did not report its outcome.",
        )

        with self._condition:
            self._legacy_unload_transitions.pop(key, None)

    def active_count(self, host: str, port: int, model: str) -> int:
        """Return the current number of active requests for a model."""
        key = self._make_key(host, port, model)

        with self._condition:
            return self._active_requests.get(key, 0)

    @contextmanager
    def request(
        self,
        host: str,
        port: int,
        model: str,
        timeout: Optional[float] = None,
    ) -> Iterator[None]:
        """Register a request and guarantee release when its scope exits.

        The optional timeout bounds waiting for an in-progress unload.
        """
        key = self.acquire(host, port, model, timeout=timeout)
        try:
            yield
        finally:
            self.release(key)


model_request_registry = ModelRequestRegistry()
