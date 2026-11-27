"""FastAPI WebSocket endpoint for call lifecycle application events (no raw audio)."""

import json

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.api.dependencies import get_ws_dependencies
from app.core.errors import AppError
from app.core.logging import get_logger

logger = get_logger(__name__)

router = APIRouter(tags=["websocket"])


@router.websocket("/ws/calls/{call_id}")
async def call_events_websocket(
    websocket: WebSocket,
    call_id: str,
    participant_identity: str = Query(default=""),
) -> None:
    """Stream lifecycle events for an authorized participant in a single call session."""
    manager, hub = get_ws_dependencies(websocket)

    try:
        session = await manager.authorize_participant(
            call_id, participant_identity, allow_terminal=False
        )
    except AppError as exc:
        if exc.code == "call_not_found":
            close_code = 4404
        elif exc.code == "call_already_ended":
            close_code = 4409
        else:
            close_code = 4403
        await websocket.close(code=close_code, reason=exc.code)
        return

    await websocket.accept()
    await hub.connect(call_id, websocket)
    logger.info(
        "WebSocket connected call_id=%s participant=%s",
        call_id,
        participant_identity,
    )

    try:
        await websocket.send_json(
            {
                "event": "call.snapshot",
                "call_id": call_id,
                "data": session.to_response().model_dump(mode="json"),
            }
        )

        while True:
            message = await websocket.receive()
            msg_type = message.get("type")
            if msg_type == "websocket.disconnect":
                break

            # Enforce separation of media and control planes: never transmit raw audio here.
            if message.get("bytes") is not None:
                await websocket.send_json(
                    {
                        "event": "error",
                        "call_id": call_id,
                        "data": {
                            "code": "raw_audio_not_allowed",
                            "message": "Raw audio frames are not permitted on the application WebSocket; use LiveKit.",
                        },
                    }
                )
                await websocket.close(code=1003, reason="Binary audio frames prohibited")
                break

            text_payload = message.get("text")
            if text_payload is None:
                continue

            try:
                parsed = json.loads(text_payload)
                if not isinstance(parsed, dict) or not isinstance(parsed.get("event"), str):
                    raise ValueError("Payload must be a JSON object with a string 'event' field")
                event_name = parsed["event"]
                event_data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
                await manager.handle_client_event(
                    call_id=call_id,
                    participant_identity=participant_identity,
                    event_name=event_name,
                    data=event_data,
                )
            except AppError as exc:
                await websocket.send_json(
                    {
                        "event": "error",
                        "call_id": call_id,
                        "data": {"code": exc.code, "message": exc.message},
                    }
                )
            except ValueError as exc:
                await websocket.send_json(
                    {
                        "event": "error",
                        "call_id": call_id,
                        "data": {"code": "invalid_ws_payload", "message": str(exc)},
                    }
                )
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        await hub.disconnect(call_id, websocket)
        logger.info(
            "WebSocket disconnected call_id=%s participant=%s",
            call_id,
            participant_identity,
        )
