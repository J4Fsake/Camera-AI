import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useLocation } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  ArrowLeft,
  Play,
  Pause,
  FastForward,
  Rewind,
  ShieldAlert,
} from "lucide-react";
import { useToast } from "@/hooks/use-toast";
import { supabase } from "@/integrations/supabase/client";
import {
  ApiError,
  getPlaybackUrl,
  getRecordings,
  type PlaybackChunk,
  type RecordingRange,
} from "@/lib/api";

interface Camera {
  id: string;
  name: string;
  location: string | null;
}

interface CameraEvent {
  id: string;
  /** Epoch seconds. */
  at: number;
  label: string;
}

/** Seconds before an event the player starts from, so the cause is visible. */
const EVENT_LEAD_SECONDS = 5;
const DAY_SECONDS_FALLBACK = 24 * 3600;

const pad = (n: number) => String(n).padStart(2, "0");

/** Epoch seconds -> local HH:MM:SS. */
const formatTime = (seconds: number) => {
  const d = new Date(seconds * 1000);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
};

const VideoPlayback = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const { toast } = useToast();
  const videoRef = useRef<HTMLVideoElement>(null);
  const timelineRef = useRef<HTMLDivElement>(null);

  const { camera, date, at } =
    (location.state as { camera: Camera; date: string; at?: number }) || {};

  const [ranges, setRanges] = useState<RecordingRange[]>([]);
  const [events, setEvents] = useState<CameraEvent[]>([]);
  const [loading, setLoading] = useState(true);
  const [buffering, setBuffering] = useState(false);
  const [isPlaying, setIsPlaying] = useState(false);
  const [playbackSpeed, setPlaybackSpeed] = useState(1);
  // Absolute position (epoch seconds) of the play head.
  const [position, setPosition] = useState<number | null>(null);

  // The chunk the <video> is showing, the newest request (older answers are dropped) and whether to
  // start playing once the chunk has loaded.
  const chunkRef = useRef<PlaybackChunk | null>(null);
  const requestRef = useRef(0);
  const autoplayRef = useRef(false);
  const speedRef = useRef(1);

  // The selected local day, as [start, end) in epoch seconds (DST days are 23/25 h long).
  const day = useMemo(() => {
    if (!date) return null;
    const [y, m, d] = date.split("-").map(Number);
    const start = new Date(y, m - 1, d);
    const end = new Date(y, m - 1, d + 1);
    if (Number.isNaN(start.getTime())) return null;
    return { start: start.getTime() / 1000, end: end.getTime() / 1000 };
  }, [date]);
  const daySpan = day ? day.end - day.start : DAY_SECONDS_FALLBACK;

  const rangesRef = useRef<RecordingRange[]>([]);
  rangesRef.current = ranges;

  // Start playing at `t`: the server cuts the video there (media_server) or names the segment and
  // the offset (legacy_ws). In a gap it answers with the next recording.
  const playAt = useCallback(
    async (t: number, autoplay: boolean) => {
      const video = videoRef.current;
      if (!camera || !video) return;
      const range = rangesRef.current.find((r) => r.end > t);
      if (!range) {
        toast({ title: "Không có video sau thời điểm này" });
        video.pause();
        return;
      }
      const from = Math.max(t, range.start);
      const requestId = ++requestRef.current;
      setBuffering(true);
      try {
        // Ask for no more than this recording holds (the server also caps the chunk length).
        const chunk = await getPlaybackUrl(camera, from, range.end - from);
        if (requestId !== requestRef.current) return;
        chunkRef.current = chunk;
        autoplayRef.current = autoplay;
        video.src = chunk.url;
        video.defaultPlaybackRate = speedRef.current;
        video.load();
        setPosition(chunk.start);
      } catch (error) {
        if (requestId !== requestRef.current) return;
        setBuffering(false);
        toast({
          variant: "destructive",
          title: "Lỗi",
          description:
            error instanceof ApiError || error instanceof Error
              ? error.message
              : "Không thể phát video",
        });
      }
    },
    [camera, toast]
  );

  // Recorded spans + events of the day.
  useEffect(() => {
    if (!camera || !date || !day) {
      navigate("/videos");
      return;
    }
    let cancelled = false;
    (async () => {
      try {
        setLoading(true);
        const [recordings, eventsResult] = await Promise.all([
          getRecordings(
            camera,
            new Date(day.start * 1000),
            new Date(day.end * 1000)
          ),
          supabase
            .from("events")
            .select("id, started_at, identity_name, zone_names")
            .eq("camera_id", camera.id)
            .gte("started_at", new Date(day.start * 1000).toISOString())
            .lt("started_at", new Date(day.end * 1000).toISOString())
            .order("started_at", { ascending: true }),
        ]);
        if (cancelled) return;
        setRanges(recordings.ranges);
        rangesRef.current = recordings.ranges;
        if (eventsResult.error) {
          // e.g. the P1-7 events migration is not applied: the timeline just has no markers
          console.warn("Cannot load events:", eventsResult.error.message);
        } else {
          setEvents(
            (eventsResult.data ?? []).map((e) => ({
              id: e.id,
              at: Date.parse(e.started_at) / 1000,
              label: `${e.identity_name ?? "Người lạ"} → ${
                e.zone_names.join(", ") || "?"
              }`,
            }))
          );
        }
      } catch (error) {
        if (cancelled) return;
        toast({
          variant: "destructive",
          title: "Lỗi",
          description:
            error instanceof Error
              ? error.message
              : "Không thể tải danh sách video",
        });
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [camera?.id, date]);

  // Once the day is loaded: jump to the clicked event (from the dashboard) or show the first frame.
  useEffect(() => {
    if (loading || ranges.length === 0 || !videoRef.current) return;
    if (chunkRef.current) return;
    if (at !== undefined) playAt(at - EVENT_LEAD_SECONDS, true);
    else playAt(ranges[0].start, false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [loading, ranges]);

  const handleLoadedMetadata = () => {
    const video = videoRef.current;
    const chunk = chunkRef.current;
    if (!video || !chunk) return;
    video.playbackRate = speedRef.current;
    if (chunk.offsetSeconds > 0) video.currentTime = chunk.offsetSeconds;
    setBuffering(false);
    if (autoplayRef.current) {
      video.play().catch((err) => console.log("Auto-play prevented:", err));
    }
  };

  const handleTimeUpdate = () => {
    const video = videoRef.current;
    const chunk = chunkRef.current;
    if (!video || !chunk) return;
    setPosition(chunk.start + (video.currentTime - chunk.offsetSeconds));
  };

  // The URL covers one recording (up to the server's chunk size): ask for what comes next.
  const handleEnded = () => {
    const chunk = chunkRef.current;
    if (!chunk) return;
    const next = chunk.start + chunk.durationSeconds;
    if (rangesRef.current.some((r) => r.end > next + 0.5)) {
      playAt(next, true);
    } else {
      setIsPlaying(false);
    }
  };

  const handlePlayPause = () => {
    const video = videoRef.current;
    if (!video) return;
    if (video.paused) {
      if (!chunkRef.current && ranges.length > 0) playAt(ranges[0].start, true);
      else video.play().catch((err) => console.log("Play prevented:", err));
    } else {
      video.pause();
    }
  };

  const handleSkip = (seconds: number) => {
    if (position === null) return;
    playAt(position + seconds, isPlaying);
  };

  const handleSpeedChange = (speed: string) => {
    const value = parseFloat(speed);
    setPlaybackSpeed(value);
    speedRef.current = value;
    const video = videoRef.current;
    if (video) {
      video.defaultPlaybackRate = value;
      video.playbackRate = value;
    }
  };

  const handleTimelineClick = (e: React.MouseEvent<HTMLDivElement>) => {
    const bar = timelineRef.current;
    if (!bar || !day) return;
    const rect = bar.getBoundingClientRect();
    const fraction = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width));
    playAt(day.start + fraction * daySpan, true);
  };

  const fraction = (t: number) =>
    day ? Math.min(1, Math.max(0, (t - day.start) / daySpan)) : 0;

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <p className="text-muted-foreground">Đang tải...</p>
      </div>
    );
  }

  const hours = [0, 3, 6, 9, 12, 15, 18, 21, 24];

  return (
    <div className="min-h-screen bg-gradient-to-br from-background via-background to-muted/20">
      <header className="border-b bg-card/50 backdrop-blur-sm">
        <div className="container mx-auto px-4 py-4">
          <div className="flex items-center gap-3">
            <Button
              onClick={() => navigate("/videos")}
              variant="ghost"
              size="sm"
            >
              <ArrowLeft className="mr-2 h-4 w-4" />
              Quay lại
            </Button>
            <div>
              <h1 className="text-2xl font-bold">{camera?.name}</h1>
              <p className="text-sm text-muted-foreground">{date}</p>
            </div>
          </div>
        </div>
      </header>

      <main className="container mx-auto px-4 py-8">
        <Card className="p-6">
          {ranges.length > 0 ? (
            <>
              <div className="relative bg-black rounded-lg overflow-hidden mb-4">
                <video
                  ref={videoRef}
                  className="w-full aspect-video"
                  onLoadedMetadata={handleLoadedMetadata}
                  onTimeUpdate={handleTimeUpdate}
                  onEnded={handleEnded}
                  onPlay={() => setIsPlaying(true)}
                  onPause={() => setIsPlaying(false)}
                  onWaiting={() => setBuffering(true)}
                  onPlaying={() => setBuffering(false)}
                  onError={() => {
                    if (videoRef.current?.getAttribute("src")) {
                      setBuffering(false);
                      toast({
                        variant: "destructive",
                        title: "Lỗi",
                        description: "Không phát được video",
                      });
                    }
                  }}
                />
                <div className="absolute bottom-4 left-4 bg-black/70 px-3 py-1 rounded text-white text-sm font-mono">
                  {position !== null ? formatTime(position) : "--:--:--"}
                  {buffering && " ..."}
                </div>
              </div>

              <div className="space-y-4">
                <div className="flex items-center gap-3 mb-2">
                  <Button
                    onClick={() => handleSkip(-10)}
                    size="sm"
                    variant="outline"
                  >
                    <Rewind className="h-4 w-4 mr-1" />
                    10s
                  </Button>

                  <Button onClick={handlePlayPause} size="lg" className="mx-2">
                    {isPlaying ? (
                      <Pause className="h-6 w-6" />
                    ) : (
                      <Play className="h-6 w-6" />
                    )}
                  </Button>

                  <Button
                    onClick={() => handleSkip(10)}
                    size="sm"
                    variant="outline"
                  >
                    <FastForward className="h-4 w-4 mr-1" />
                    10s
                  </Button>

                  <div className="flex items-center gap-2 ml-auto">
                    <label className="text-sm font-medium">Tốc độ:</label>
                    <Select
                      value={String(playbackSpeed)}
                      onValueChange={handleSpeedChange}
                    >
                      <SelectTrigger className="w-[100px]">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="0.5">0.5x</SelectItem>
                        <SelectItem value="1">1x</SelectItem>
                        <SelectItem value="2">2x</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                </div>

                {/* 24 h timeline: green = has video, red = intrusion event, line = play head */}
                <div>
                  <div
                    ref={timelineRef}
                    onClick={handleTimelineClick}
                    className="relative h-10 rounded-md bg-muted cursor-pointer overflow-hidden"
                    role="slider"
                    aria-label="Dòng thời gian trong ngày"
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={Math.round(
                      position !== null ? fraction(position) * 100 : 0
                    )}
                  >
                    {ranges.map((r) => (
                      <div
                        key={r.start}
                        className="absolute top-0 bottom-0 bg-primary/60"
                        style={{
                          left: `${fraction(r.start) * 100}%`,
                          width: `${Math.max(
                            0.15,
                            (fraction(r.end) - fraction(r.start)) * 100
                          )}%`,
                        }}
                        title={`${formatTime(r.start)} - ${formatTime(r.end)}`}
                      />
                    ))}
                    {events.map((event) => (
                      <button
                        key={event.id}
                        type="button"
                        className="absolute top-0 bottom-0 w-1.5 -ml-[3px] bg-destructive hover:bg-destructive/70"
                        style={{ left: `${fraction(event.at) * 100}%` }}
                        title={`${formatTime(event.at)} · ${event.label}`}
                        onClick={(e) => {
                          e.stopPropagation();
                          playAt(event.at - EVENT_LEAD_SECONDS, true);
                        }}
                      />
                    ))}
                    {position !== null && (
                      <div
                        className="absolute top-0 bottom-0 w-0.5 bg-foreground pointer-events-none"
                        style={{ left: `${fraction(position) * 100}%` }}
                      />
                    )}
                  </div>
                  <div className="relative h-4 mt-1 text-xs text-muted-foreground font-mono">
                    {hours.map((h) => (
                      <span
                        key={h}
                        className="absolute -translate-x-1/2"
                        style={{ left: `${(h / 24) * 100}%` }}
                      >
                        {pad(h)}h
                      </span>
                    ))}
                  </div>
                </div>

                {events.length > 0 && (
                  <div>
                    <h2 className="flex items-center gap-2 text-sm font-semibold mb-2">
                      <ShieldAlert className="h-4 w-4" />
                      Sự kiện trong ngày ({events.length})
                    </h2>
                    <ul className="divide-y rounded-md border">
                      {events.map((event) => (
                        <li key={event.id}>
                          <button
                            type="button"
                            className="flex w-full items-center gap-3 px-3 py-2 text-left text-sm hover:bg-muted"
                            onClick={() =>
                              playAt(event.at - EVENT_LEAD_SECONDS, true)
                            }
                          >
                            <span className="font-mono text-muted-foreground">
                              {formatTime(event.at)}
                            </span>
                            <span>{event.label}</span>
                          </button>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            </>
          ) : (
            <div className="text-center py-8 text-muted-foreground">
              Không có video nào trong ngày này
            </div>
          )}
        </Card>
      </main>
    </div>
  );
};

export default VideoPlayback;
