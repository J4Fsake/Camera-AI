import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { useToast } from "@/hooks/use-toast";
import { searchEvents, type EventSearchResponse, type EventSearchResult } from "@/lib/api";
import { Search, ShieldCheck, Video } from "lucide-react";

interface SearchCamera {
  id: string;
  name: string;
  ai_descriptions_enabled: boolean | null;
}

const EXAMPLES = [
  "Tuần trước ai vào khu kho sau 10 giờ tối?",
  "Người mặc áo đỏ ở cổng hôm qua",
  "Người lạ xuất hiện lúc nửa đêm",
];

const localDate = (when: Date) =>
  `${when.getFullYear()}-${String(when.getMonth() + 1).padStart(2, "0")}-${String(when.getDate()).padStart(2, "0")}`;

/** Human-readable summary of what the model understood, so the user can spot a misread question. */
function describeFilter(result: EventSearchResponse, cameraNames: Record<string, string>): string[] {
  const f = result.filter;
  const parts: string[] = [];
  const fmt = (iso: string) => new Date(iso).toLocaleString("vi-VN", { timeZone: result.timezone });
  if (f.camera_ids.length > 0 && f.camera_ids.length < Object.keys(cameraNames).length) {
    parts.push(`Camera: ${f.camera_ids.map((id) => cameraNames[id] ?? id).join(", ")}`);
  }
  if (f.zone_names.length > 0) parts.push(`Khu vực: ${f.zone_names.join(", ")}`);
  if (f.time_from || f.time_to) {
    parts.push(`Từ ${f.time_from ? fmt(f.time_from) : "…"} đến ${f.time_to ? fmt(f.time_to) : "nay"}`);
  }
  if (f.time_of_day_from && f.time_of_day_to) {
    parts.push(`Giờ trong ngày: ${f.time_of_day_from}–${f.time_of_day_to}`);
  }
  if (f.identity) parts.push(f.identity === "unknown" ? "Người lạ" : `Người: ${f.identity}`);
  if (f.text_terms.length > 0) parts.push(`Mô tả: ${f.text_terms.join(" / ")}`);
  return parts;
}

/**
 * Natural-language event search (P5-1). States which cameras let Claude see their snapshots (opt-in per
 * camera in the camera settings); the search itself only sends the question text.
 */
export function EventSearch({ cameras }: { cameras: SearchCamera[] }) {
  const navigate = useNavigate();
  const { toast } = useToast();
  const [query, setQuery] = useState("");
  const [loading, setLoading] = useState(false);
  const [response, setResponse] = useState<EventSearchResponse | null>(null);

  const cameraNames = Object.fromEntries(cameras.map((c) => [c.id, c.name]));
  const optedIn = cameras.filter((c) => c.ai_descriptions_enabled);

  const run = async (text: string) => {
    const q = text.trim();
    if (!q) return;
    setQuery(q);
    setLoading(true);
    try {
      setResponse(await searchEvents(q));
    } catch (error: unknown) {
      setResponse(null);
      toast({
        variant: "destructive",
        title: "Không tìm được",
        description: error instanceof Error ? error.message : "Lỗi không xác định",
      });
    } finally {
      setLoading(false);
    }
  };

  // The playback page starts 5 s before the event.
  const openPlayback = (event: EventSearchResult) => {
    const when = new Date(event.started_at);
    navigate("/video-playback", {
      state: {
        camera: { id: event.camera_id, name: event.camera_name, location: null },
        date: localDate(when),
        at: event.playbackAt ?? when.getTime() / 1000,
      },
    });
  };

  const understood = response ? describeFilter(response, cameraNames) : [];

  return (
    <Card className="mt-8">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-lg">
          <Search className="h-5 w-5" />
          Tìm sự kiện bằng câu hỏi
        </CardTitle>
        <CardDescription>
          Ví dụ: “{EXAMPLES[0]}”. Câu hỏi được gửi tới Claude (Anthropic) để chuyển thành bộ lọc; kết quả chỉ gồm
          camera của bạn.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void run(query);
          }}
        >
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={EXAMPLES[1]}
            maxLength={500}
            aria-label="Câu hỏi tìm sự kiện"
          />
          <Button type="submit" disabled={loading || !query.trim()}>
            {loading ? "Đang tìm..." : "Tìm"}
          </Button>
        </form>
        <div className="flex flex-wrap gap-2">
          {EXAMPLES.map((example) => (
            <Button key={example} variant="outline" size="sm" disabled={loading} onClick={() => void run(example)}>
              {example}
            </Button>
          ))}
        </div>

        <p className="flex items-start gap-2 text-xs text-muted-foreground">
          <ShieldCheck className="h-4 w-4 shrink-0 mt-0.5" />
          {optedIn.length === 0 ? (
            <span>
              Không có camera nào gửi ảnh cho Claude: sự kiện chưa được mô tả bằng AI nên chỉ lọc được theo thời
              gian, khu vực và người quen. Bật “Mô tả sự kiện bằng AI” trong cài đặt camera để tìm theo trang phục.
            </span>
          ) : (
            <span>
              Ảnh người trong sự kiện của {optedIn.map((c) => c.name).join(", ")} được gửi cho Claude (Anthropic) để
              mô tả. Camera khác ({cameras.length - optedIn.length}) không bao giờ gửi ảnh.
            </span>
          )}
        </p>

        {response && (
          <div className="space-y-3">
            {understood.length > 0 && (
              <div className="flex flex-wrap items-center gap-1 text-xs">
                <span className="text-muted-foreground">Đã hiểu:</span>
                {understood.map((part) => (
                  <Badge key={part} variant="secondary">
                    {part}
                  </Badge>
                ))}
              </div>
            )}
            {response.notes.map((note) => (
              <p key={note} className="text-sm text-muted-foreground">
                {note}
              </p>
            ))}
            {response.results.length === 0 ? (
              <p className="text-sm text-muted-foreground">Không có sự kiện nào khớp.</p>
            ) : (
              <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
                {response.results.map((event) => (
                  <li key={event.id} className="overflow-hidden rounded-lg border bg-card">
                    {event.snapshotUrl ? (
                      <img
                        src={event.snapshotUrl}
                        alt={`Sự kiện ${event.camera_name}`}
                        loading="lazy"
                        className="aspect-video w-full object-cover bg-muted"
                      />
                    ) : (
                      <div className="aspect-video w-full bg-muted flex items-center justify-center text-xs text-muted-foreground">
                        Không có ảnh
                      </div>
                    )}
                    <div className="space-y-1 p-3 text-sm">
                      <p className="font-mono text-xs text-muted-foreground">
                        {new Date(event.started_at).toLocaleString("vi-VN")}
                      </p>
                      <p className="font-medium">
                        {event.camera_name} · {event.identity_name ?? "Người lạ"} →{" "}
                        {event.zone_names.join(", ") || "?"}
                      </p>
                      {event.description?.description && (
                        <p className="text-muted-foreground">{event.description.description}</p>
                      )}
                      <Button variant="ghost" size="sm" className="h-7 px-0" onClick={() => openPlayback(event)}>
                        <Video className="h-4 w-4 mr-1" />
                        Xem video
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
            <p className="text-xs text-muted-foreground">
              {response.usage.model} · {response.usage.input_tokens + response.usage.output_tokens} token · ≈ $
              {response.usage.cost_usd.toFixed(4)}
            </p>
          </div>
        )}
      </CardContent>
    </Card>
  );
}
