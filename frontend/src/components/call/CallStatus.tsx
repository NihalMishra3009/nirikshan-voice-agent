import type {
  CallAudioHealth,
  CallStatus as CallStatusType,
  LiveKitConnectionState,
  MicPermissionStatus,
  WebSocketConnectionState,
} from "../../types/calls";

interface CallStatusProps {
  callId: string | null;
  roomName: string | null;
  callStatus: CallStatusType | "IDLE";
  connectionState: LiveKitConnectionState;
  micPermission: MicPermissionStatus;
  isPublishingAudio: boolean;
  subscribedAudioCount: number;
  isMuted?: boolean;
  wsState?: WebSocketConnectionState;
  audioHealth?: CallAudioHealth | null;
}

const STATUS_BADGE_STYLES: Record<string, string> = {
  IDLE: "bg-slate-800 text-slate-300 border-slate-700",
  CREATED: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  CONNECTING: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  ACTIVE: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  ENDING: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  COMPLETED: "bg-slate-800 text-slate-300 border-slate-600",
  FAILED: "bg-rose-500/15 text-rose-300 border-rose-500/30",
};

const AUDIO_BADGE_STYLES: Record<string, string> = {
  IDLE: "bg-slate-800 text-slate-300 border-slate-700",
  CONNECTING: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  WAITING_FOR_BORROWER: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  SUBSCRIBING: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  STREAMING: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  RECONNECTING: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  DEGRADED: "bg-orange-500/15 text-orange-300 border-orange-500/30",
  FAILED: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  STOPPING: "bg-slate-800 text-slate-300 border-slate-600",
  STOPPED: "bg-slate-800 text-slate-300 border-slate-600",
};

function resolveDisplayAudioState(
  audioHealth: CallAudioHealth | null | undefined,
  isMuted: boolean
): { label: string; styleKey: string } {
  if (!audioHealth) {
    return { label: "IDLE", styleKey: "IDLE" };
  }
  if (audioHealth.ingestion_status === "RECONNECTING") {
    return { label: "RECONNECTING", styleKey: "RECONNECTING" };
  }
  if (audioHealth.consumer_state === "STREAMING" && isMuted) {
    return { label: "MUTED (STREAMING)", styleKey: "WAITING_FOR_BORROWER" };
  }
  return {
    label: audioHealth.consumer_state,
    styleKey: audioHealth.consumer_state,
  };
}

export function CallStatus({
  callId,
  roomName,
  callStatus,
  connectionState,
  micPermission,
  isPublishingAudio,
  subscribedAudioCount,
  isMuted = false,
  wsState = "disconnected",
  audioHealth = null,
}: CallStatusProps) {
  const badgeStyle =
    STATUS_BADGE_STYLES[callStatus] ?? STATUS_BADGE_STYLES.IDLE;
  const audioDisplay = resolveDisplayAudioState(audioHealth, isMuted);
  const audioBadgeStyle =
    AUDIO_BADGE_STYLES[audioDisplay.styleKey] ?? AUDIO_BADGE_STYLES.IDLE;

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="text-xs font-medium uppercase tracking-wider text-slate-400">
              Call Session Status
            </p>
            <p
              data-testid="call-id-value"
              className="mt-1 font-mono text-sm text-white"
            >
              {callId ?? "No active call"}
            </p>
          </div>
          <span
            data-testid="call-status-badge"
            className={`rounded-full border px-3 py-1 text-xs font-semibold ${badgeStyle}`}
          >
            {callStatus}
          </span>
        </div>

        <dl className="mt-4 grid grid-cols-2 gap-4 border-t border-slate-800 pt-4 text-xs sm:grid-cols-5">
          <div>
            <dt className="text-slate-400">LiveKit Connection</dt>
            <dd
              data-testid="livekit-connection-state"
              className="mt-1 font-mono font-medium text-slate-100"
            >
              {connectionState}
            </dd>
          </div>
          <div>
            <dt className="text-slate-400">Microphone Permission</dt>
            <dd
              data-testid="mic-permission-state"
              className="mt-1 font-mono font-medium text-slate-100"
            >
              {micPermission}
            </dd>
          </div>
          <div>
            <dt className="text-slate-400">Local Mic Publishing</dt>
            <dd className="mt-1 font-mono font-medium text-slate-100">
              {isPublishingAudio ? (isMuted ? "muted" : "publishing") : "idle"}
            </dd>
          </div>
          <div>
            <dt className="text-slate-400">Subscribed Remote Audio</dt>
            <dd
              data-testid="subscribed-audio-count"
              className="mt-1 font-mono font-medium text-slate-100"
            >
              {subscribedAudioCount}
            </dd>
          </div>
          <div>
            <dt className="text-slate-400">WebSocket Control</dt>
            <dd
              data-testid="ws-connection-state"
              className="mt-1 font-mono font-medium text-slate-100"
            >
              {wsState}
            </dd>
          </div>
        </dl>

        {roomName && (
          <p className="mt-3 text-xs text-slate-400">
            Room: <span className="font-mono text-slate-300">{roomName}</span>
          </p>
        )}
      </div>

      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <p className="text-xs font-medium uppercase tracking-wider text-slate-400">
              Backend Audio Ingestion
            </p>
            <p className="mt-1 font-mono text-xs text-slate-400">
              {audioHealth?.consumer_identity ?? "Consumer not attached"}
            </p>
          </div>
          <span
            data-testid="audio-consumer-state"
            className={`rounded-full border px-3 py-1 text-xs font-semibold ${audioBadgeStyle}`}
          >
            {audioDisplay.label}
          </span>
        </div>

        <dl className="mt-4 grid grid-cols-2 gap-4 border-t border-slate-800 pt-4 text-xs sm:grid-cols-4">
          <div>
            <dt className="text-slate-400">Frames Received</dt>
            <dd
              data-testid="audio-frames-received"
              className="mt-1 font-mono font-medium text-slate-100"
            >
              {audioHealth?.frames_received ?? 0}
            </dd>
          </div>
          <div>
            <dt className="text-slate-400">Frames Dropped</dt>
            <dd
              data-testid="audio-frames-dropped"
              className="mt-1 font-mono font-medium text-slate-100"
            >
              {audioHealth?.frames_dropped ?? 0}
            </dd>
          </div>
          <div>
            <dt className="text-slate-400">Discontinuities</dt>
            <dd
              data-testid="audio-discontinuities"
              className="mt-1 font-mono font-medium text-slate-100"
            >
              {audioHealth?.discontinuity_count ?? 0}
            </dd>
          </div>
          <div>
            <dt className="text-slate-400">Queue Depth / Cap</dt>
            <dd
              data-testid="audio-queue-depth"
              className="mt-1 font-mono font-medium text-slate-100"
            >
              {audioHealth
                ? `${audioHealth.current_queue_depth} / ${audioHealth.app_queue_capacity}`
                : "0 / 25"}
            </dd>
          </div>
        </dl>

        {(audioHealth?.degraded_reason || audioHealth?.last_error) && (
          <p
            data-testid="audio-health-issue"
            className="mt-3 rounded border border-orange-500/30 bg-orange-500/10 px-3 py-2 text-xs text-orange-200"
          >
            {audioHealth.degraded_reason ?? audioHealth.last_error}
            {audioHealth.last_error && audioHealth.degraded_reason
              ? `: ${audioHealth.last_error}`
              : ""}
          </p>
        )}
      </div>
    </div>
  );
}