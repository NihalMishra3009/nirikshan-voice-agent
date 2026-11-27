import type {
  CallStatus,
  LiveKitConnectionState,
  ParticipantRole,
} from "../../types/calls";

interface CallControlsProps {
  mode: "primary" | "test";
  callStatus: CallStatus | "IDLE";
  connectionState: LiveKitConnectionState;
  isPublishingAudio: boolean;
  isMuted: boolean;
  busy: boolean;
  participantRole: ParticipantRole | null;
  onStartCall: () => void;
  onJoinTestParticipant: () => void;
  onToggleMute: () => void;
  onEndCall: () => void;
}

export function CallControls({
  mode,
  callStatus,
  connectionState,
  isPublishingAudio,
  isMuted,
  busy,
  participantRole,
  onStartCall,
  onJoinTestParticipant,
  onToggleMute,
  onEndCall,
}: CallControlsProps) {
  const isInLiveSession =
    connectionState === "connected" ||
    connectionState === "connecting" ||
    callStatus === "CONNECTING" ||
    callStatus === "ACTIVE";

  const canMute = isPublishingAudio && connectionState === "connected";

  return (
    <div className="flex flex-wrap items-center gap-3">
      {mode === "primary" ? (
        <button
          type="button"
          onClick={onStartCall}
          disabled={busy || isInLiveSession}
          className="rounded-lg bg-indigo-600 px-4 py-2 text-sm font-semibold text-white transition hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy && !isInLiveSession ? "Starting..." : "Start Call"}
        </button>
      ) : (
        <button
          type="button"
          onClick={onJoinTestParticipant}
          disabled={busy || connectionState === "connected"}
          className="rounded-lg bg-amber-600 px-4 py-2 text-sm font-semibold text-white transition hover:bg-amber-500 disabled:cursor-not-allowed disabled:opacity-50"
        >
          {busy && connectionState !== "connected"
            ? "Joining..."
            : "Join as Test Participant"}
        </button>
      )}

      <button
        type="button"
        onClick={onToggleMute}
        disabled={!canMute || busy}
        className={`rounded-lg border px-4 py-2 text-sm font-medium transition disabled:cursor-not-allowed disabled:opacity-50 ${
          isMuted
            ? "border-amber-500/50 bg-amber-500/15 text-amber-200 hover:bg-amber-500/25"
            : "border-slate-700 bg-slate-800 text-slate-100 hover:bg-slate-700"
        }`}
      >
        {isMuted ? "Unmute Microphone" : "Mute Microphone"}
      </button>

      <button
        type="button"
        onClick={onEndCall}
        disabled={
          busy ||
          (!isInLiveSession && connectionState === "disconnected")
        }
        className="rounded-lg border border-rose-500/40 bg-rose-600/20 px-4 py-2 text-sm font-semibold text-rose-200 transition hover:bg-rose-600/35 disabled:cursor-not-allowed disabled:opacity-50"
      >
        {participantRole === "test_participant"
          ? "Leave Test Call"
          : "End Call"}
      </button>
    </div>
  );
}
