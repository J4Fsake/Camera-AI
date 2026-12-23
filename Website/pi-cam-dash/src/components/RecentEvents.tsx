import { useEffect, useState } from "react";
import { supabase } from "@/integrations/supabase/client";
import type { Tables } from "@/integrations/supabase/types";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { ShieldAlert } from "lucide-react";

type EventRow = Pick<
  Tables<"events">,
  "id" | "camera_id" | "zone_names" | "identity_name" | "started_at" | "notify_status"
>;

type ChannelStatus = { status?: string; error?: string | null };

const STATUS_VARIANT: Record<string, "default" | "secondary" | "destructive" | "outline"> = {
  sent: "default",
  partial: "secondary",
  failed: "destructive",
  skipped: "outline",
};

/** Last intrusion events written by CameraServer (table `events`, RLS: own cameras only). */
export function RecentEvents({ cameraNames }: { cameraNames: Record<string, string> }) {
  const [events, setEvents] = useState<EventRow[]>([]);
  const [unavailable, setUnavailable] = useState(false);

  useEffect(() => {
    let cancelled = false;
    supabase
      .from("events")
      .select("id, camera_id, zone_names, identity_name, started_at, notify_status")
      .order("started_at", { ascending: false })
      .limit(10)
      .then(({ data, error }) => {
        if (cancelled) return;
        if (error) {
          // e.g. the P1-7 migration has not been applied yet
          console.warn("Cannot load events:", error.message);
          setUnavailable(true);
          return;
        }
        setEvents(data ?? []);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  if (unavailable) return null;

  return (
    <Card className="mt-8">
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-lg">
          <ShieldAlert className="h-5 w-5" />
          Sự kiện gần đây
        </CardTitle>
        <CardDescription>10 lần xâm nhập vùng cấm gần nhất</CardDescription>
      </CardHeader>
      <CardContent>
        {events.length === 0 ? (
          <p className="text-sm text-muted-foreground">Chưa có sự kiện nào</p>
        ) : (
          <ul className="divide-y">
            {events.map((event) => {
              const channels = Object.entries(
                (event.notify_status ?? {}) as Record<string, ChannelStatus>
              );
              return (
                <li key={event.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2 text-sm">
                  <span className="font-mono text-muted-foreground">
                    {new Date(event.started_at).toLocaleString("vi-VN")}
                  </span>
                  <span className="font-medium">{cameraNames[event.camera_id] ?? "Camera"}</span>
                  <span>
                    {event.identity_name ?? "Người lạ"} → {event.zone_names.join(", ") || "?"}
                  </span>
                  <span className="flex gap-1">
                    {channels.map(([channel, s]) => (
                      <Badge
                        key={channel}
                        variant={STATUS_VARIANT[s?.status ?? ""] ?? "outline"}
                        title={s?.error ?? undefined}
                      >
                        {channel}: {s?.status ?? "?"}
                      </Badge>
                    ))}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}
