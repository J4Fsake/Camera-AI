import { useState, useEffect, useRef } from "react";
import { useNavigate, useLocation } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Slider } from "@/components/ui/slider";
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
  SkipForward,
  SkipBack,
  FastForward,
  Rewind,
} from "lucide-react";
import { useToast } from "@/hooks/use-toast";
import { apiPost, getPlaybackToken, playVideoUrl } from "@/lib/api";

// /video_day_detail segment. started_at/ended_at are full ISO timestamps (with offset); start/end
// are the server-local HH:MM:SS kept for old servers.
interface ApiSegment {
  file: string;
  start: string;
  end: string;
  started_at?: string;
  ended_at?: string;
  duration_ms?: number;
}

interface VideoSegment extends ApiSegment {
  // Epoch seconds (absolute), so the timeline is right whatever the browser's time zone.
  startSeconds: number;
  endSeconds: number;
}

interface Camera {
  id: string;
  name: string;
  stream_url: string;
  location: string | null;
}

const VideoPlayback = () => {
  const navigate = useNavigate();
  const location = useLocation();
  const { toast } = useToast();
  const videoRef = useRef<HTMLVideoElement>(null);
  const nextVideoRef = useRef<HTMLVideoElement>(null);

  const { camera, date } =
    (location.state as { camera: Camera; date: string }) || {};

  const [segments, setSegments] = useState<VideoSegment[]>([]);
  const [currentSegmentIndex, setCurrentSegmentIndex] = useState(0);
  const [isPlaying, setIsPlaying] = useState(false);
  const [playbackSpeed, setPlaybackSpeed] = useState(1);
  const [currentTimeInDay, setCurrentTimeInDay] = useState(0);
  const [loading, setLoading] = useState(true);
  // <video src> cannot send the bearer header: it uses a playback token (reused until near expiry).
  const playbackTokenRef = useRef<{ token: string; expiresAt: number } | null>(
    null
  );

  useEffect(() => {
    if (!camera || !date) {
      navigate("/videos");
      return;
    }
    fetchVideoSegments(date);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [camera, date]);

  const playbackToken = async (): Promise<string> => {
    const cached = playbackTokenRef.current;
    if (cached && cached.expiresAt - Date.now() > 120_000) return cached.token;
    const { token, expires_in } = await getPlaybackToken(camera);
    playbackTokenRef.current = {
      token,
      expiresAt: Date.now() + expires_in * 1000,
    };
    return token;
  };

  // Old servers only send HH:MM:SS: read it as local time of the selected day.
  const legacyToEpoch = (day: string, timeStr: string): number =>
    new Date(`${day}T${timeStr}`).getTime() / 1000;

  const toSegment = (seg: ApiSegment, day: string): VideoSegment => {
    const startSeconds = seg.started_at
      ? Date.parse(seg.started_at) / 1000
      : legacyToEpoch(day, seg.start);
    let endSeconds = seg.ended_at
      ? Date.parse(seg.ended_at) / 1000
      : legacyToEpoch(day, seg.end);
    if (endSeconds < startSeconds) endSeconds += 24 * 3600; // legacy segment past midnight
    return { ...seg, startSeconds, endSeconds };
  };

  const fetchVideoSegments = async (selectedDate: string) => {
    try {
      setLoading(true);
      const data = await apiPost<{ segments?: ApiSegment[] }>(
        camera,
        "/video_day_detail",
        { camera_id: camera.id, day: selectedDate }
      );
      const processedSegments: VideoSegment[] = (data.segments || [])
        .map((seg) => toSegment(seg, selectedDate))
        .filter((seg) => Number.isFinite(seg.startSeconds))
        .sort((a, b) => a.startSeconds - b.startSeconds);

      setSegments(processedSegments);
      if (processedSegments.length > 0) {
        setCurrentSegmentIndex(0);
      }
    } catch (error: any) {
      toast({
        variant: "destructive",
        title: "Lỗi",
        description: error.message || "Không thể tải danh sách video",
      });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (segments.length === 0 || !camera) return;
    let cancelled = false;

    const loadSegment = async () => {
      let token: string;
      try {
        token = await playbackToken();
      } catch (error: any) {
        toast({
          variant: "destructive",
          title: "Lỗi",
          description: error.message || "Không thể lấy quyền phát video",
        });
        return;
      }
      if (cancelled || !videoRef.current) return;

      const segment = segments[currentSegmentIndex];
      const videoUrl = playVideoUrl(camera, `${date}/${segment.file}`, token);
      videoRef.current.src = videoUrl;
      videoRef.current.load();

      // Auto-play when segment changes (if was playing)
      if (isPlaying) {
        videoRef.current
          .play()
          .catch((err) => console.log("Auto-play prevented:", err));
      }

      // Preload next video
      if (currentSegmentIndex + 1 < segments.length && nextVideoRef.current) {
        const nextSegment = segments[currentSegmentIndex + 1];
        const nextVideoUrl = playVideoUrl(
          camera,
          `${date}/${nextSegment.file}`,
          token
        );
        nextVideoRef.current.src = nextVideoUrl;
        nextVideoRef.current.load();
      }
    };

    loadSegment();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentSegmentIndex, segments, date]);

  const handlePlayPause = () => {
    if (videoRef.current) {
      if (isPlaying) {
        videoRef.current.pause();
      } else {
        videoRef.current.play();
      }
      setIsPlaying(!isPlaying);
    }
  };

  const handleSkip = (seconds: number) => {
    if (videoRef.current && segments.length > 0) {
      const segment = segments[currentSegmentIndex];
      const currentVideoTime = videoRef.current.currentTime;
      const newVideoTime = currentVideoTime + seconds;
      const videoDuration =
        videoRef.current.duration || segment.endSeconds - segment.startSeconds;

      // Check if new time is within current segment
      if (newVideoTime >= 0 && newVideoTime <= videoDuration) {
        // Stay in current segment
        videoRef.current.currentTime = newVideoTime;
      } else if (newVideoTime > videoDuration && seconds > 0) {
        // Moving forward past current segment
        if (currentSegmentIndex < segments.length - 1) {
          const overflow = newVideoTime - videoDuration;
          setCurrentSegmentIndex(currentSegmentIndex + 1);
          setTimeout(() => {
            if (videoRef.current) {
              videoRef.current.currentTime = Math.min(
                overflow,
                videoRef.current.duration || overflow
              );
              if (isPlaying) {
                videoRef.current
                  .play()
                  .catch((err) => console.log("Auto-play prevented:", err));
              }
            }
          }, 100);
        } else {
          // At last segment, go to end
          videoRef.current.currentTime = videoDuration;
        }
      } else if (newVideoTime < 0 && seconds < 0) {
        // Moving backward past current segment
        if (currentSegmentIndex > 0) {
          const underflow = Math.abs(newVideoTime);
          setCurrentSegmentIndex(currentSegmentIndex - 1);
          setTimeout(() => {
            if (videoRef.current) {
              const prevDuration = videoRef.current.duration || 0;
              videoRef.current.currentTime = Math.max(
                0,
                prevDuration - underflow
              );
              if (isPlaying) {
                videoRef.current
                  .play()
                  .catch((err) => console.log("Auto-play prevented:", err));
              }
            }
          }, 100);
        } else {
          // At first segment, go to start
          videoRef.current.currentTime = 0;
        }
      }
    }
  };

  const handleSpeedChange = (speed: string) => {
    const speedValue = parseFloat(speed);
    setPlaybackSpeed(speedValue);
    if (videoRef.current) {
      videoRef.current.playbackRate = speedValue;
    }
  };

  const handleTimeUpdate = () => {
    if (videoRef.current && segments.length > 0) {
      const segment = segments[currentSegmentIndex];
      const timeInSegment = videoRef.current.currentTime;
      const totalTime = segment.startSeconds + timeInSegment;
      setCurrentTimeInDay(totalTime);
    }
  };

  const handleVideoEnded = () => {
    if (currentSegmentIndex < segments.length - 1) {
      setCurrentSegmentIndex(currentSegmentIndex + 1);
    } else {
      setIsPlaying(false);
    }
  };

  const seekToTimeInDay = (requested: number) => {
    // Find which segment contains this time; in a gap (camera offline), jump to the next segment.
    for (let i = 0; i < segments.length; i++) {
      const segment = segments[i];
      const timeInSeconds = Math.max(requested, segment.startSeconds);
      if (timeInSeconds <= segment.endSeconds) {
        const wasPlaying = isPlaying;
        if (i !== currentSegmentIndex) {
          setCurrentSegmentIndex(i);
          // Wait for video to load, then seek
          setTimeout(() => {
            if (videoRef.current) {
              const offsetInSegment = timeInSeconds - segment.startSeconds;
              videoRef.current.currentTime = offsetInSegment;
              if (wasPlaying) {
                videoRef.current.play();
              }
            }
          }, 100);
        } else {
          if (videoRef.current) {
            const offsetInSegment = timeInSeconds - segment.startSeconds;
            videoRef.current.currentTime = offsetInSegment;
          }
        }
        return;
      }
    }
  };

  // Calculate timeline range from actual segments
  const timelineStart = segments.length > 0 ? segments[0].startSeconds : 0;
  const timelineEnd =
    segments.length > 0 ? segments[segments.length - 1].endSeconds : 24 * 3600;
  const timelineRange = timelineEnd - timelineStart;

  const handleSliderChange = (value: number[]) => {
    const totalSeconds = timelineStart + (value[0] / 100) * timelineRange;
    seekToTimeInDay(totalSeconds);
  };

  // Absolute epoch seconds → local HH:MM:SS.
  const formatTime = (seconds: number) => {
    const d = new Date(seconds * 1000);
    return [d.getHours(), d.getMinutes(), d.getSeconds()]
      .map((n) => String(n).padStart(2, "0"))
      .join(":");
  };

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center">
        <p className="text-muted-foreground">Đang tải...</p>
      </div>
    );
  }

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
          {segments.length > 0 ? (
            <>
              <div className="relative bg-black rounded-lg overflow-hidden mb-4">
                <video
                  ref={videoRef}
                  className="w-full aspect-video"
                  onTimeUpdate={handleTimeUpdate}
                  onEnded={handleVideoEnded}
                  controls
                  onError={(e) => console.error("Video error:", e)}
                  onLoadedData={() => console.log("Video loaded successfully")}
                />
                <video ref={nextVideoRef} className="hidden" />

                <div className="absolute bottom-4 left-4 bg-black/70 px-3 py-1 rounded text-white text-sm font-mono">
                  {formatTime(currentTimeInDay)}
                </div>
              </div>

              <div className="space-y-4">
                <div className="flex items-center gap-3 mb-6">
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

                <div className="flex items-center gap-2">
                  <span className="text-sm text-muted-foreground font-mono">
                    {formatTime(timelineStart)}
                  </span>
                  <Slider
                    value={[
                      ((currentTimeInDay - timelineStart) / timelineRange) *
                        100,
                    ]}
                    onValueChange={handleSliderChange}
                    max={100}
                    step={0.1}
                    className="flex-1"
                  />
                  <span className="text-sm text-muted-foreground font-mono">
                    {formatTime(timelineEnd)}
                  </span>
                </div>

                <div className="text-center text-sm text-muted-foreground">
                  Đoạn {currentSegmentIndex + 1}/{segments.length} •{" "}
                  {segments[currentSegmentIndex] &&
                    `${formatTime(
                      segments[currentSegmentIndex].startSeconds
                    )} - ${formatTime(segments[currentSegmentIndex].endSeconds)}`}
                </div>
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
