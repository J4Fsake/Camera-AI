export type Json =
  | string
  | number
  | boolean
  | null
  | { [key: string]: Json | undefined }
  | Json[];

export type Database = {
  // Allows to automatically instantiate createClient with right options
  // instead of createClient<Database, { PostgrestVersion: 'XX' }>(URL, KEY)
  __InternalSupabase: {
    PostgrestVersion: "13.0.5";
  };
  public: {
    Tables: {
      ai_usage: {
        Row: {
          calls: number;
          cost_usd: number;
          day: string;
          input_tokens: number;
          kind: string;
          output_tokens: number;
          updated_at: string;
          user_id: string;
        };
        Insert: {
          calls?: number;
          cost_usd?: number;
          day: string;
          input_tokens?: number;
          kind: string;
          output_tokens?: number;
          updated_at?: string;
          user_id: string;
        };
        Update: {
          calls?: number;
          cost_usd?: number;
          day?: string;
          input_tokens?: number;
          kind?: string;
          output_tokens?: number;
          updated_at?: string;
          user_id?: string;
        };
        Relationships: [];
      };
      cameras: {
        Row: {
          ai_descriptions_enabled: boolean;
          created_at: string | null;
          device_token_created_at: string | null;
          device_token_hash: string | null;
          face_recognition_enabled: boolean | null;
          id: string;
          is_online: boolean | null;
          location: string | null;
          name: string;
          person_detection_enabled: boolean | null;
          stream_url: string | null;
          updated_at: string | null;
          user_id: string;
        };
        Insert: {
          ai_descriptions_enabled?: boolean;
          created_at?: string | null;
          device_token_created_at?: string | null;
          device_token_hash?: string | null;
          face_recognition_enabled?: boolean | null;
          id?: string;
          is_online?: boolean | null;
          location?: string | null;
          name: string;
          person_detection_enabled?: boolean | null;
          stream_url?: string | null;
          updated_at?: string | null;
          user_id: string;
        };
        Update: {
          ai_descriptions_enabled?: boolean;
          created_at?: string | null;
          device_token_created_at?: string | null;
          device_token_hash?: string | null;
          face_recognition_enabled?: boolean | null;
          id?: string;
          is_online?: boolean | null;
          location?: string | null;
          name?: string;
          person_detection_enabled?: boolean | null;
          stream_url?: string | null;
          updated_at?: string | null;
          user_id?: string;
        };
        Relationships: [];
      };
      conversations: {
        Row: {
          created_at: string;
          id: string;
          last_message: string | null;
          unread_count: number | null;
          updated_at: string;
          user_id: string;
        };
        Insert: {
          created_at?: string;
          id?: string;
          last_message?: string | null;
          unread_count?: number | null;
          updated_at?: string;
          user_id: string;
        };
        Update: {
          created_at?: string;
          id?: string;
          last_message?: string | null;
          unread_count?: number | null;
          updated_at?: string;
          user_id?: string;
        };
        Relationships: [
          {
            foreignKeyName: "conversations_user_id_fkey";
            columns: ["user_id"];
            isOneToOne: false;
            referencedRelation: "profiles";
            referencedColumns: ["id"];
          }
        ];
      };
      events: {
        Row: {
          ai_description: Json | null;
          ai_search: unknown;
          camera_id: string;
          created_at: string;
          id: string;
          identity_name: string | null;
          identity_score: number | null;
          notify_status: Json;
          snapshot_path: string | null;
          started_at: string;
          track_id: number | null;
          type: string;
          user_id: string;
          zone_ids: string[];
          zone_names: string[];
        };
        Insert: {
          ai_description?: Json | null;
          camera_id: string;
          created_at?: string;
          id?: string;
          identity_name?: string | null;
          identity_score?: number | null;
          notify_status?: Json;
          snapshot_path?: string | null;
          started_at: string;
          track_id?: number | null;
          type?: string;
          user_id: string;
          zone_ids?: string[];
          zone_names?: string[];
        };
        Update: {
          ai_description?: Json | null;
          camera_id?: string;
          created_at?: string;
          id?: string;
          identity_name?: string | null;
          identity_score?: number | null;
          notify_status?: Json;
          snapshot_path?: string | null;
          started_at?: string;
          track_id?: number | null;
          type?: string;
          user_id?: string;
          zone_ids?: string[];
          zone_names?: string[];
        };
        Relationships: [
          {
            foreignKeyName: "events_camera_id_fkey";
            columns: ["camera_id"];
            isOneToOne: false;
            referencedRelation: "cameras";
            referencedColumns: ["id"];
          }
        ];
      };
      images: {
        Row: {
          camera_id: string;
          created_at: string | null;
          description: string | null;
          detected_at: string | null;
          id: string;
          image_url: string;
          user_id: string;
        };
        Insert: {
          camera_id: string;
          created_at?: string | null;
          description?: string | null;
          detected_at?: string | null;
          id?: string;
          image_url: string;
          user_id: string;
        };
        Update: {
          camera_id?: string;
          created_at?: string | null;
          description?: string | null;
          detected_at?: string | null;
          id?: string;
          image_url?: string;
          user_id?: string;
        };
        Relationships: [
          {
            foreignKeyName: "images_camera_id_fkey";
            columns: ["camera_id"];
            isOneToOne: false;
            referencedRelation: "cameras";
            referencedColumns: ["id"];
          }
        ];
      };
      known_faces: {
        Row: {
          album_name: string;
          camera_id: string;
          created_at: string;
          id: string;
          image_url: string;
          updated_at: string;
          user_id: string;
        };
        Insert: {
          album_name: string;
          camera_id: string;
          created_at?: string;
          id?: string;
          image_url: string;
          updated_at?: string;
          user_id: string;
        };
        Update: {
          album_name?: string;
          camera_id?: string;
          created_at?: string;
          id?: string;
          image_url?: string;
          updated_at?: string;
          user_id?: string;
        };
        Relationships: [
          {
            foreignKeyName: "known_faces_camera_id_fkey";
            columns: ["camera_id"];
            isOneToOne: false;
            referencedRelation: "cameras";
            referencedColumns: ["id"];
          }
        ];
      };
      messages: {
        Row: {
          content: string;
          conversation_id: string;
          created_at: string;
          id: string;
          is_admin: boolean;
          is_read: boolean;
          sender_id: string;
        };
        Insert: {
          content: string;
          conversation_id: string;
          created_at?: string;
          id?: string;
          is_admin?: boolean;
          is_read?: boolean;
          sender_id: string;
        };
        Update: {
          content?: string;
          conversation_id?: string;
          created_at?: string;
          id?: string;
          is_admin?: boolean;
          is_read?: boolean;
          sender_id?: string;
        };
        Relationships: [
          {
            foreignKeyName: "messages_conversation_id_fkey";
            columns: ["conversation_id"];
            isOneToOne: false;
            referencedRelation: "conversations";
            referencedColumns: ["id"];
          }
        ];
      };
      notification_accounts: {
        Row: {
          created_at: string;
          id: string;
          type: Database["public"]["Enums"]["notification_type"];
          user_id: string;
          value: string;
        };
        Insert: {
          created_at?: string;
          id?: string;
          type: Database["public"]["Enums"]["notification_type"];
          user_id: string;
          value: string;
        };
        Update: {
          created_at?: string;
          id?: string;
          type?: Database["public"]["Enums"]["notification_type"];
          user_id?: string;
          value?: string;
        };
        Relationships: [];
      };
      notification_log: {
        Row: {
          attempts: number;
          channel: string;
          created_at: string;
          error: string | null;
          event_id: string;
          id: number;
          recipient: string;
          status: string;
          updated_at: string;
          user_id: string;
        };
        Insert: {
          attempts?: number;
          channel: string;
          created_at?: string;
          error?: string | null;
          event_id: string;
          id?: never;
          recipient: string;
          status: string;
          updated_at?: string;
          user_id: string;
        };
        Update: {
          attempts?: number;
          channel?: string;
          created_at?: string;
          error?: string | null;
          event_id?: string;
          id?: never;
          recipient?: string;
          status?: string;
          updated_at?: string;
          user_id?: string;
        };
        Relationships: [
          {
            foreignKeyName: "notification_log_event_id_fkey";
            columns: ["event_id"];
            isOneToOne: false;
            referencedRelation: "events";
            referencedColumns: ["id"];
          }
        ];
      };
      profiles: {
        Row: {
          created_at: string | null;
          full_name: string;
          id: string;
          phone_number: string | null;
          updated_at: string | null;
        };
        Insert: {
          created_at?: string | null;
          full_name: string;
          id: string;
          phone_number?: string | null;
          updated_at?: string | null;
        };
        Update: {
          created_at?: string | null;
          full_name?: string;
          id?: string;
          phone_number?: string | null;
          updated_at?: string | null;
        };
        Relationships: [];
      };
      recordings: {
        Row: {
          camera_id: string;
          codec: string;
          created_at: string;
          duration_ms: number | null;
          ended_at: string | null;
          id: string;
          path: string;
          size_bytes: number | null;
          started_at: string;
          user_id: string;
        };
        Insert: {
          camera_id: string;
          codec?: string;
          created_at?: string;
          duration_ms?: number | null;
          ended_at?: string | null;
          id?: string;
          path: string;
          size_bytes?: number | null;
          started_at: string;
          user_id: string;
        };
        Update: {
          camera_id?: string;
          codec?: string;
          created_at?: string;
          duration_ms?: number | null;
          ended_at?: string | null;
          id?: string;
          path?: string;
          size_bytes?: number | null;
          started_at?: string;
          user_id?: string;
        };
        Relationships: [
          {
            foreignKeyName: "recordings_camera_id_fkey";
            columns: ["camera_id"];
            isOneToOne: false;
            referencedRelation: "cameras";
            referencedColumns: ["id"];
          }
        ];
      };
      restricted_zones: {
        Row: {
          camera_id: string;
          created_at: string | null;
          id: string;
          name: string;
          polygon_points: Json;
          updated_at: string | null;
          user_id: string;
        };
        Insert: {
          camera_id: string;
          created_at?: string | null;
          id?: string;
          name: string;
          polygon_points: Json;
          updated_at?: string | null;
          user_id: string;
        };
        Update: {
          camera_id?: string;
          created_at?: string | null;
          id?: string;
          name?: string;
          polygon_points?: Json;
          updated_at?: string | null;
          user_id?: string;
        };
        Relationships: [
          {
            foreignKeyName: "restricted_zones_camera_id_fkey";
            columns: ["camera_id"];
            isOneToOne: false;
            referencedRelation: "cameras";
            referencedColumns: ["id"];
          }
        ];
      };
      user_roles: {
        Row: {
          created_at: string | null;
          id: string;
          role: Database["public"]["Enums"]["app_role"];
          user_id: string;
        };
        Insert: {
          created_at?: string | null;
          id?: string;
          role: Database["public"]["Enums"]["app_role"];
          user_id: string;
        };
        Update: {
          created_at?: string | null;
          id?: string;
          role?: Database["public"]["Enums"]["app_role"];
          user_id?: string;
        };
        Relationships: [];
      };
      videos: {
        Row: {
          camera_id: string;
          created_at: string | null;
          description: string | null;
          id: string;
          recorded_at: string | null;
          user_id: string;
          video_url: string;
        };
        Insert: {
          camera_id: string;
          created_at?: string | null;
          description?: string | null;
          id?: string;
          recorded_at?: string | null;
          user_id: string;
          video_url: string;
        };
        Update: {
          camera_id?: string;
          created_at?: string | null;
          description?: string | null;
          id?: string;
          recorded_at?: string | null;
          user_id?: string;
          video_url?: string;
        };
        Relationships: [
          {
            foreignKeyName: "videos_camera_id_fkey";
            columns: ["camera_id"];
            isOneToOne: false;
            referencedRelation: "cameras";
            referencedColumns: ["id"];
          }
        ];
      };
    };
    Views: {
      [_ in never]: never;
    };
    Functions: {
      ai_usage_add: {
        Args: {
          p_calls: number;
          p_cost_usd: number;
          p_day: string;
          p_input_tokens: number;
          p_kind: string;
          p_output_tokens: number;
          p_user_id: string;
        };
        Returns: undefined;
      };
      has_role: {
        Args: {
          _role: Database["public"]["Enums"]["app_role"];
          _user_id: string;
        };
        Returns: boolean;
      };
      search_events: {
        Args: {
          p_camera_ids: string[];
          p_identity?: string | null;
          p_limit?: number;
          p_text_terms?: string[];
          p_time_from?: string | null;
          p_time_to?: string | null;
          p_tod_from?: string | null;
          p_tod_to?: string | null;
          p_tz?: string;
          p_user_id: string;
          p_zone_names?: string[];
        };
        Returns: {
          ai_description: Json | null;
          camera_id: string;
          id: string;
          identity_name: string | null;
          rank: number;
          snapshot_path: string | null;
          started_at: string;
          user_id: string;
          zone_names: string[];
        }[];
      };
    };
    Enums: {
      app_role: "admin" | "user";
      notification_type: "gmail" | "telegram" | "sms";
    };
    CompositeTypes: {
      [_ in never]: never;
    };
  };
};

type DatabaseWithoutInternals = Omit<Database, "__InternalSupabase">;

type DefaultSchema = DatabaseWithoutInternals[Extract<
  keyof Database,
  "public"
>];

export type Tables<
  DefaultSchemaTableNameOrOptions extends
    | keyof (DefaultSchema["Tables"] & DefaultSchema["Views"])
    | { schema: keyof DatabaseWithoutInternals },
  TableName extends DefaultSchemaTableNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals;
  }
    ? keyof (DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"] &
        DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Views"])
    : never = never
> = DefaultSchemaTableNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals;
}
  ? (DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"] &
      DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Views"])[TableName] extends {
      Row: infer R;
    }
    ? R
    : never
  : DefaultSchemaTableNameOrOptions extends keyof (DefaultSchema["Tables"] &
      DefaultSchema["Views"])
  ? (DefaultSchema["Tables"] &
      DefaultSchema["Views"])[DefaultSchemaTableNameOrOptions] extends {
      Row: infer R;
    }
    ? R
    : never
  : never;

export type TablesInsert<
  DefaultSchemaTableNameOrOptions extends
    | keyof DefaultSchema["Tables"]
    | { schema: keyof DatabaseWithoutInternals },
  TableName extends DefaultSchemaTableNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals;
  }
    ? keyof DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"]
    : never = never
> = DefaultSchemaTableNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals;
}
  ? DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"][TableName] extends {
      Insert: infer I;
    }
    ? I
    : never
  : DefaultSchemaTableNameOrOptions extends keyof DefaultSchema["Tables"]
  ? DefaultSchema["Tables"][DefaultSchemaTableNameOrOptions] extends {
      Insert: infer I;
    }
    ? I
    : never
  : never;

export type TablesUpdate<
  DefaultSchemaTableNameOrOptions extends
    | keyof DefaultSchema["Tables"]
    | { schema: keyof DatabaseWithoutInternals },
  TableName extends DefaultSchemaTableNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals;
  }
    ? keyof DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"]
    : never = never
> = DefaultSchemaTableNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals;
}
  ? DatabaseWithoutInternals[DefaultSchemaTableNameOrOptions["schema"]]["Tables"][TableName] extends {
      Update: infer U;
    }
    ? U
    : never
  : DefaultSchemaTableNameOrOptions extends keyof DefaultSchema["Tables"]
  ? DefaultSchema["Tables"][DefaultSchemaTableNameOrOptions] extends {
      Update: infer U;
    }
    ? U
    : never
  : never;

export type Enums<
  DefaultSchemaEnumNameOrOptions extends
    | keyof DefaultSchema["Enums"]
    | { schema: keyof DatabaseWithoutInternals },
  EnumName extends DefaultSchemaEnumNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals;
  }
    ? keyof DatabaseWithoutInternals[DefaultSchemaEnumNameOrOptions["schema"]]["Enums"]
    : never = never
> = DefaultSchemaEnumNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals;
}
  ? DatabaseWithoutInternals[DefaultSchemaEnumNameOrOptions["schema"]]["Enums"][EnumName]
  : DefaultSchemaEnumNameOrOptions extends keyof DefaultSchema["Enums"]
  ? DefaultSchema["Enums"][DefaultSchemaEnumNameOrOptions]
  : never;

export type CompositeTypes<
  PublicCompositeTypeNameOrOptions extends
    | keyof DefaultSchema["CompositeTypes"]
    | { schema: keyof DatabaseWithoutInternals },
  CompositeTypeName extends PublicCompositeTypeNameOrOptions extends {
    schema: keyof DatabaseWithoutInternals;
  }
    ? keyof DatabaseWithoutInternals[PublicCompositeTypeNameOrOptions["schema"]]["CompositeTypes"]
    : never = never
> = PublicCompositeTypeNameOrOptions extends {
  schema: keyof DatabaseWithoutInternals;
}
  ? DatabaseWithoutInternals[PublicCompositeTypeNameOrOptions["schema"]]["CompositeTypes"][CompositeTypeName]
  : PublicCompositeTypeNameOrOptions extends keyof DefaultSchema["CompositeTypes"]
  ? DefaultSchema["CompositeTypes"][PublicCompositeTypeNameOrOptions]
  : never;

export const Constants = {
  public: {
    Enums: {
      app_role: ["admin", "user"],
      notification_type: ["gmail", "telegram", "sms"],
    },
  },
} as const;
