"""AI worker process (P2-2): ``python -m app.worker`` (run from ``CameraServer/``).

Reads every online camera from MediaMTX over RTSP, runs the shared pipeline (InferenceEngine,
ByteTrack, zones, intrusion, FaceWorker) and publishes to Redis:
``detections:<camera_id>`` stream, ``events`` stream (+ snapshot on the shared volume; the event
consumer, ``python -m app.event_consumer``, stores and notifies), listens on the ``control`` channel. ``/metrics`` + ``/healthz`` on ``WORKER_METRICS_PORT`` (9100).
Never imports FastAPI (checked by tests/test_worker.py).
"""

import logging
import signal
import sys
import threading
import time

from app.core.config import env_file_note, settings
from app.core.logging import setup_logging
from app.core.metrics import EVENT_QUEUE_DEPTH

logger = logging.getLogger("app.worker")


def build_pipeline_factory(*, redis_client, publisher, inference_engine, face_worker,
                           zone_service, face_recognition_service, cfg=None):
    """``factory(camera_id, flags) -> CameraPipeline`` reading RTSP and publishing to Redis."""
    from app.database.repositories.camera_repository import CameraRepository
    from app.messaging.redis_bus import RedisDetectionSink, StreamEventSink
    from app.pipeline.camera_pipeline import CameraPipeline
    from app.pipeline.rtsp_source import RtspFrameSource
    from app.worker.discovery import rtsp_url
    from app.worker.service import FR, PD, CameraUnknown

    cfg = cfg or settings

    def factory(camera_id: str, flags: dict):
        user_id = CameraRepository.get_user_id(camera_id)
        if not user_id:
            raise CameraUnknown(camera_id)
        zone_service.load_zones(camera_id)
        zones = zone_service.get_zones(camera_id)
        gallery = face_recognition_service.load_embeddings(camera_id)
        url = rtsp_url(cfg.mediamtx_rtsp_url, camera_id, cfg.mediamtx_internal_user, cfg.mediamtx_internal_password)
        source = RtspFrameSource(camera_id, url, open_timeout=cfg.rtsp_open_timeout_seconds,
                                 read_timeout=cfg.rtsp_read_timeout_seconds,
                                 backoff_max=cfg.rtsp_reconnect_max_seconds)
        # Snapshot + XADD events only: the events row and the notifications belong to the event
        # consumer (python -m app.event_consumer, P2-3).
        event_sink = StreamEventSink(camera_id, redis_client, maxlen=cfg.events_stream_maxlen,
                                     group=cfg.event_consumer_group)
        pipeline = CameraPipeline(
            camera_id, user_id,
            source=source,
            sinks=[RedisDetectionSink(publisher, camera_id)],
            event_sink=event_sink,
            inference_engine=inference_engine,
            face_worker=face_worker,
            frame_skip=cfg.worker_frame_skip,
            person_detection=flags.get(PD, False),
            face_recognition=flags.get(FR, False),
            zones=zones,
            gallery=gallery,
            thread_name=f"worker-{camera_id[:8]}",
        )
        EVENT_QUEUE_DEPTH.labels(camera_id).set_function(event_sink.queue_depth)
        return pipeline

    return factory


def main() -> int:
    setup_logging(settings.log_level, settings.log_format)
    if not settings.redis_url:
        logger.error("REDIS_URL is not set: the AI worker publishes to Redis and cannot run without it")
        return 2
    if settings.pipeline_mode != "media_server":
        logger.warning("PIPELINE_MODE=%s: the API runs the AI for websocket cameras itself; this worker only "
                       "processes cameras that publish to MediaMTX", settings.pipeline_mode)
    if not settings.mediamtx_internal_password:
        logger.warning("MEDIAMTX_INTERNAL_PASSWORD is not set: MediaMTX will refuse the worker's API and RTSP reads")

    from app.ai.inference_engine import get_inference_engine
    from app.database.repositories.camera_repository import CameraRepository
    from app.messaging.redis_bus import ControlSubscriber, StreamPublisher, connect
    from app.services.face_embedding_service import FaceEmbeddingService
    from app.services.face_recognition_service import FaceRecognitionService
    from app.services.face_worker import get_face_worker
    from app.services.restricted_zone_service import RestrictedZoneService
    from app.worker.discovery import MediaMTXClient
    from app.worker.http import HealthServer
    from app.worker.service import WorkerService

    stop = threading.Event()

    def _on_signal(signum, _frame):
        logger.info("Signal %s: shutting down", signum)
        stop.set()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    redis_client = connect(settings.redis_url)
    publisher = StreamPublisher(redis_client, maxlen=settings.detections_stream_maxlen)
    engine = get_inference_engine()
    engine.start()
    face_worker = get_face_worker()
    zone_service = RestrictedZoneService()
    face_recognition_service = FaceRecognitionService(FaceEmbeddingService())

    def load_zones(camera_id):
        zone_service.load_zones(camera_id)
        return zone_service.get_zones(camera_id)

    service = WorkerService(
        discovery=MediaMTXClient(settings.mediamtx_api_url, settings.mediamtx_internal_user,
                                 settings.mediamtx_internal_password),
        pipeline_factory=build_pipeline_factory(
            redis_client=redis_client, publisher=publisher, inference_engine=engine, face_worker=face_worker,
            zone_service=zone_service, face_recognition_service=face_recognition_service),
        flags_reader=CameraRepository.get_state_of_camera,
        zone_loader=load_zones,
        gallery_loader=face_recognition_service.load_embeddings,
        # cameras.is_online is written by the API from MediaMTX's path state (P2-4, BUG-22): it must stay
        # correct while the worker is down, and one writer avoids two processes racing on the column.
        online_writer=None,
    )
    subscriber = ControlSubscriber(redis_client, service.handle_control, on_subscribed=service.resync)
    interval = settings.worker_discovery_interval_seconds

    def health():
        last = service.last_tick
        alive = last is not None and time.monotonic() - last < 3 * interval + 30
        body = {
            "status": "ok" if alive else "stalled",
            "pipelines": len(service.pipelines),
            "online_cameras": len(service.online),
            "redis_publisher": publisher.connected,
            "control_subscribed": subscriber.connected,
            "discovery_ok": not service._discovery_failed,
        }
        return alive, body

    http = None
    if settings.worker_metrics_port:
        http = HealthServer(settings.worker_metrics_host, settings.worker_metrics_port, health,
                            settings.metrics_token)
        http.start()

    logger.info(env_file_note())
    logger.info("AI worker starting (MediaMTX API %s, RTSP %s, discovery every %.1f s, frame_skip %d)",
                settings.mediamtx_api_url, settings.mediamtx_rtsp_url, interval, settings.worker_frame_skip)
    try:
        engine.warmup()   # load the detector before the first camera (blocking, seconds)
        publisher.start()
        subscriber.start()
        while not stop.is_set():
            try:
                service.tick()
            except Exception:
                logger.exception("Worker tick failed")
            stop.wait(interval)
    finally:
        subscriber.stop()
        service.stop_all()
        publisher.stop()
        face_worker.stop()
        engine.stop()
        if http is not None:
            http.stop()
        logger.info("AI worker stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
