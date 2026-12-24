"""The device-neutral boundary: checks a request, runs it on one driver, reports what happened.

The adapter decides whether an action is possible and bounded, not whether it is
allowed: permission is decided elsewhere, and a device-side refusal here overrides it.
"""

import asyncio
import json
from dataclasses import replace
from datetime import datetime, timedelta

from .contract import (
    ActionRequest, ActionResult, Availability, AvailabilityStatement, CapabilityStatement, Clock,
    Connection, DeviceIdentity, Driver, DriverError, DriverKind, Effect, Motion, MotionReport, Observation, Status,
)
from .mobility import (
    CAPABILITIES, MOBILITY, OPERATIONS, QUANTITIES, SENSING, STATUS, InvalidRequest, check_parameters,
    operations_of, required_capability, to_motion,
)

# A request may not stay valid longer than this, so an old one cannot move a device later.
MAX_REQUEST_LIFETIME = timedelta(seconds=10)
MAX_REMEMBERED_REQUESTS = 1000


class PhysicalAdapter:
    def __init__(self, driver: Driver, clock: Clock | None = None, *,
                 motion_margin_seconds: float = 1.5, stop_timeout_seconds: float = 2.0) -> None:
        self._driver = driver
        self._clock = clock or Clock()
        self._motion_margin = motion_margin_seconds
        self._stop_timeout = stop_timeout_seconds
        self._moving = False
        self._stops = 0
        self._latest = self._clock.now()
        # request_id -> (fingerprint, expiry, result or None while running)
        self._ledger: dict[str, tuple[str, datetime, ActionResult | None]] = {}

    @property
    def identity(self) -> DeviceIdentity:
        return self._driver.identity

    @property
    def connection(self) -> Connection:
        return self._driver.connection

    async def connect(self) -> None:
        await self._driver.connect()

    async def disconnect(self) -> None:
        try:
            if self._moving:
                await self.stop()
        finally:
            await self._driver.disconnect()

    async def stop(self) -> None:
        """Local stop. Needs no request, freshness or session. Raises DriverError if unconfirmed."""
        self._stops += 1
        try:
            await asyncio.wait_for(self._driver.stop(), self._stop_timeout)
        except TimeoutError:
            raise DriverError("stop_not_confirmed") from None

    def capabilities(self) -> tuple[CapabilityStatement, ...]:
        """What the device offers now. Declares ability only: no trust, grant or permission."""
        statements = {
            MOBILITY: self._driver.mobility(),
            # Status is answered even when the device is not connected.
            STATUS: AvailabilityStatement(Availability.AVAILABLE, self._now()),
            **{SENSING[quantity]: statement for quantity, statement in self.sensing().items()},
        }
        return tuple(CapabilityStatement(c, operations_of(c), statement) for c, statement in statements.items())

    def sensing(self) -> dict[str, AvailabilityStatement]:
        """Every quantity in the vocabulary; one the driver does not mention is unknown."""
        known = self._driver.sensing()
        missing = AvailabilityStatement(Availability.UNKNOWN, self._now(), "not_reported_by_driver")
        return {quantity: known.get(quantity, missing) for quantity in QUANTITIES}

    async def execute(self, request: ActionRequest) -> ActionResult:
        now = self._now()
        fingerprint = self._fingerprint(request)
        if fingerprint is None:
            return self._refuse(request, "malformed_request")
        if request.device_id != self.identity.device_id:
            return self._refuse(request, "wrong_device")
        if request.capability not in CAPABILITIES:
            return self._refuse(request, "unknown_capability")
        if request.operation not in OPERATIONS or request.operation not in operations_of(request.capability):
            return self._refuse(request, "unknown_operation")
        try:
            check_parameters(request.operation, request.parameters)
        except InvalidRequest as error:
            return self._refuse(request, str(error))
        if required_capability(request.operation, request.parameters) != request.capability:
            return self._refuse(request, "wrong_capability")

        if request.operation == "stop":
            # Always acted on, even if late or repeated: refusing a stop is never the safer choice.
            return await self._run_stop(request)

        self._forget_expired(now)
        seen = self._ledger.get(request.request_id)
        if seen is not None:
            if seen[0] != fingerprint:
                return self._refuse(request, "request_id_reused")
            if seen[2] is None:
                return self._refuse(request, "already_running")
            return replace(seen[2], replayed=True)
        if not request.issued_at <= now < request.expires_at:
            return self._refuse(request, "not_current")
        if request.expires_at - request.issued_at > MAX_REQUEST_LIFETIME:
            return self._refuse(request, "valid_for_too_long")
        if len(self._ledger) >= MAX_REMEMBERED_REQUESTS:
            return self._refuse(request, "too_many_requests")

        self._ledger[request.request_id] = (fingerprint, request.expires_at, None)
        result = self._result(request, Status.OUTCOME_UNKNOWN, Effect.UNKNOWN, "interrupted")
        try:
            result = await self._run(request)
        finally:
            self._ledger[request.request_id] = (fingerprint, request.expires_at, result)
        return result

    async def _run(self, request: ActionRequest) -> ActionResult:
        if request.operation == "status":
            # Answered when disconnected too: that is what status is for.
            return replace(self._result(request, Status.COMPLETED, Effect.NONE),
                           connection=self.connection, capabilities=self.capabilities())
        if self.connection is not Connection.CONNECTED:
            return self._refuse(request, "device_not_connected")
        if request.operation == "read":
            observation = await self._observe(request.parameters["quantity"])
            if observation.status is Availability.AVAILABLE:
                return self._result(request, Status.COMPLETED, Effect.NONE, None, (observation,))
            return self._result(request, Status.FAILED, Effect.NONE, observation.reason, (observation,))

        mobility = self._driver.mobility()
        if mobility.status is not Availability.AVAILABLE:
            return self._refuse(request, mobility.reason or "mobility_unavailable")
        if self._moving:
            return self._refuse(request, "already_moving")
        motion = to_motion(request.operation, request.parameters)
        limits = self._driver.motion_limits
        if motion.speed_percent > limits.max_speed_percent or motion.duration_ms > limits.max_duration_ms:
            return self._refuse(request, "beyond_device_limits")

        self._moving = True
        try:
            report = await self._move(motion, request.expires_at)
        finally:
            self._moving = False
        return self._result(request, report.status, report.effect, report.reason, report.observations)

    async def _move(self, motion: Motion, expires_at: datetime) -> MotionReport:
        limit = motion.duration_ms / 1000 + self._motion_margin
        stops = self._stops

        async def move_unless_stopped() -> MotionReport:
            # wait_for may start this later, so a stop can arrive first.
            if self._stops != stops:
                return MotionReport(Status.STOPPED, Effect.NONE, "stopped_before_start")
            # The driver may have to wait before it can start, so it asks again at the last moment.
            return await self._driver.move(motion, lambda: self._now() < expires_at)

        try:
            return await asyncio.wait_for(move_unless_stopped(), limit)
        except TimeoutError:
            reason = "no_confirmation_in_time"
        except asyncio.CancelledError:
            # Ctrl+C or a cancelled caller: stop first, then let the cancellation continue.
            await self._stop_after_problem("cancelled")
            raise
        except DriverError as error:
            reason = error.reason
        except Exception:
            reason = "driver_error"
        return MotionReport(Status.OUTCOME_UNKNOWN, Effect.UNKNOWN, await self._stop_after_problem(reason))

    async def _stop_after_problem(self, reason: str) -> str:
        try:
            await asyncio.shield(self.stop())
            return reason
        except Exception:
            return f"{reason}_and_stop_not_confirmed"

    async def _run_stop(self, request: ActionRequest) -> ActionResult:
        if self.connection is not Connection.CONNECTED:
            return self._result(request, Status.FAILED, Effect.NONE, "device_not_connected")
        try:
            await self.stop()
        except DriverError as error:
            return self._result(request, Status.FAILED, Effect.UNKNOWN, error.reason)
        except Exception:
            return self._result(request, Status.FAILED, Effect.UNKNOWN, "driver_error")
        return self._result(request, Status.COMPLETED, self._own_effect())

    async def _observe(self, quantity: str) -> Observation:
        try:
            return await self._driver.observe(quantity)
        except DriverError as error:
            reason = error.reason
        except Exception:
            reason = "driver_error"
        return Observation(quantity, "none", self.identity.device_id, self.identity.kind,
                           Availability.UNKNOWN, self._now(), reason=reason)

    def _own_effect(self) -> Effect:
        return Effect.SIMULATED if self.identity.kind is DriverKind.SIMULATED else Effect.PHYSICAL

    def _now(self) -> datetime:
        # Never goes backwards, so setting the computer's clock back revives no old request.
        self._latest = max(self._latest, self._clock.now())
        return self._latest

    def _forget_expired(self, now: datetime) -> None:
        for request_id in [i for i, (_, expiry, result) in self._ledger.items()
                           if expiry <= now and result is not None]:
            del self._ledger[request_id]

    @staticmethod
    def _fingerprint(request: ActionRequest) -> str | None:
        names = (request.request_id, request.actor_id, request.consumer_id, request.device_id, request.operation)
        if not all(isinstance(n, str) and 0 < len(n) <= 128 for n in names):
            return None
        for moment in (request.issued_at, request.expires_at):
            if not isinstance(moment, datetime) or moment.tzinfo is None:
                return None
        try:
            return json.dumps([*names, request.capability.id, request.capability.version,
                               dict(request.parameters), request.issued_at.isoformat(),
                               request.expires_at.isoformat()], sort_keys=True, allow_nan=False)
        except (TypeError, ValueError, AttributeError):
            return None

    def _refuse(self, request: ActionRequest, reason: str) -> ActionResult:
        return self._result(request, Status.REFUSED, Effect.NONE, reason)

    def _result(self, request, status, effect, reason=None, observations=()) -> ActionResult:
        return ActionResult(request.request_id, status, effect, self._now(), self.identity.device_id,
                            self.identity.kind, reason, tuple(observations))
