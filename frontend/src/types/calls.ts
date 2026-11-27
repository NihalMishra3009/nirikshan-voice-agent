export type CallStatus =
  | "CREATED"
  | "CONNECTING"
  | "ACTIVE"
  | "ENDING"
  | "COMPLETED"
  | "FAILED";

export type ParticipantRole = "primary" | "test_participant";

export type MicPermissionStatus =
  | "unknown"
  | "prompting"
  | "granted"
  | "denied"
  | "unavailable"
  | "error";

export type LiveKitConnectionState =
  | "disconnected"
  | "connecting"
  | "connected"
  | "reconnecting";

export interface ParticipantInfo {
  identity: string;
  name: string;
  role: ParticipantRole;
  connected: boolean;
  muted: boolean;
  joined_at: string | null;
  left_at: string | null;
}

export interface CallSession {
  call_id: string;
  room_name: string;
  status: CallStatus;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
  primary_identity: string;
  participants: ParticipantInfo[];
  is_muted: boolean;
  error_message: string | null;
}

export interface StartCallResponse {
  call_id: string;
  room_name: string;
  status: CallStatus;
  livekit_url: string;
  token: string;
  participant_identity: string;
  participant_role: ParticipantRole;
  expires_in_seconds: number;
}

export interface JoinTestParticipantResponse {
  call_id: string;
  room_name: string;
  status: CallStatus;
  livekit_url: string;
  token: string;
  participant_identity: string;
  participant_role: ParticipantRole;
  is_test_participant: boolean;
  expires_in_seconds: number;
}

export interface CallListResponse {
  calls: CallSession[];
  total: number;
}

export interface CallLifecycleEvent {
  event: string;
  call_id: string;
  timestamp?: string;
  data?: Record<string, unknown>;
}

export interface RemoteAudioParticipant {
  identity: string;
  name: string;
  isMuted: boolean;
  hasSubscribedAudio: boolean;
}

export type AudioConsumerState =
  | "STOPPED"
  | "CONNECTING"
  | "WAITING_FOR_BORROWER"
  | "SUBSCRIBING"
  | "STREAMING"
  | "DEGRADED"
  | "STOPPING"
  | "FAILED";

export type AudioIngestionStatus =
  | "INITIALIZING"
  | "STREAMING"
  | "RECONNECTING"
  | "DEGRADED"
  | "STOPPED";

export type WebSocketConnectionState =
  | "disconnected"
  | "connecting"
  | "connected"
  | "error";

export interface StreamHealthMetrics {
  call_id: string;
  room_name: string;
  participant_identity: string;
  track_identity: string;
  ingestion_status: AudioIngestionStatus;
  frames_received: number;
  frames_dropped: number;
  current_queue_depth: number;
  peak_queue_depth: number;
  discontinuity_count: number;
  last_frame_received_at: string | null;
  last_error: string | null;
}

export interface CallAudioHealth {
  call_id: string;
  room_name: string;
  expected_borrower_identity: string;
  consumer_identity: string | null;
  consumer_state: AudioConsumerState;
  ingestion_status: AudioIngestionStatus;
  degraded_reason: string | null;
  last_error: string | null;
  recovery_attempts: number;
  reconnect_attempts: number;
  recovery_in_flight: boolean;
  active_track_sid: string | null;
  frames_received: number;
  frames_dropped: number;
  current_queue_depth: number;
  peak_queue_depth: number;
  sdk_queue_capacity: number;
  app_queue_capacity: number;
  discontinuity_count: number;
  upstream_timing_gaps: number;
  last_frame_received_at: string | null;
  first_frame_received_at: string | null;
  time_to_first_frame_ms: number | null;
  last_recovery_duration_ms: number | null;
  ingestion_latency_ms_avg: number | null;
  ingestion_latency_ms_p95: number | null;
  streams: StreamHealthMetrics[];
}
