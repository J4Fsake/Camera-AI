"""Publishing control messages to the AI worker from route handlers (P2-2)."""

from fastapi import Request

from app.messaging.schemas import ControlMessage


def publish_control(request: Request, message: ControlMessage) -> int:
    """Number of workers that received ``message``; 0 when Redis is not configured, -1 if it failed
    (logged; the DB / disk already hold the new state, workers reload it when they resubscribe)."""
    bus = getattr(request.app.state, "control_bus", None)
    if bus is None:
        return 0
    return bus.publish(message)
