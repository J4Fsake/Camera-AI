"""Framework-free per-camera AI pipeline (P2-2).

``CameraPipeline`` (detect → track → zones → intrusion → face) reads frames from a ``FrameSource``
and hands every processed frame to its ``ResultSink`` objects. The same class runs inside the API
(``StreamRecorder``: websocket JPEG queue → MJPEG FrameHub, legacy_ws mode) and inside the AI worker
process (``app.worker``: RTSP from MediaMTX → Redis Streams, media_server mode). Nothing here imports
FastAPI.
"""
