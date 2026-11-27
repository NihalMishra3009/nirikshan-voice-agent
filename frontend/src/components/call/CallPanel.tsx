import { useEffect, useState } from "react";
import { useCallSession } from "../../hooks/useCallSession";
import { CallControls } from "./CallControls";
import { CallStatus } from "./CallStatus";
import { ParticipantStatus } from "./ParticipantStatus";

function readInitialMode(): { mode: "primary" | "test"; callId: string } {
  if (typeof window === "undefined") {
    return { mode: "primary", callId: "" };
  }
  const params = new URLSearchParams(window.location.search);
  const modeParam = params.get("mode");
  const callIdParam = params.get("callId") ?? "";
  return {
    mode: modeParam === "test" ? "test" : "primary",
    callId: callIdParam,
  };
}

export function CallPanel() {
  const initial = readInitialMode();
  const [mode, setMode] = useState<"primary" | "test">(initial.mode);
  const [callerName, setCallerName] = useState("Operator Browser");
  const [testParticipantName, setTestParticipantName] = useState(
    "Test Participant (Dev)"
  );
  const [joinCallId, setJoinCallId] = useState(initial.callId);

  const {
    session,
    audioHealth,
    currentStatus,
    activeCalls,
    participantIdentity,
    participantRole,
    wsState,
    events,
    busy,
    error,
    liveKit,
    refreshActiveCalls,
    startPrimaryCall,
    joinAsTestParticipant,
    toggleMute,
    finishCall,
  } = useCallSession();

  useEffect(() => {
    if (mode === "test" && !joinCallId && activeCalls.length > 0) {
      setJoinCallId(activeCalls[0].call_id);
    }
  }, [activeCalls, joinCallId, mode]);

  const testTabUrl = session?.call_id
    ? `${window.location.origin}/?mode=test&callId=${encodeURIComponent(
        session.call_id
      )}`
    : null;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-4 rounded-xl border border-slate-800 bg-slate-900/60 p-4">
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={() => setMode("primary")}
            className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
              mode === "primary"
                ? "bg-indigo-600 text-white"
                : "bg-slate-800 text-slate-300 hover:bg-slate-700"
            }`}
          >
            Caller Console
          </button>
          <button
            type="button"
            onClick={() => {
              setMode("test");
              void refreshActiveCalls();
            }}
            className={`rounded-lg px-3 py-1.5 text-xs font-semibold transition ${
              mode === "test"
                ? "bg-amber-600 text-white"
                : "bg-slate-800 text-slate-300 hover:bg-slate-700"
            }`}
          >
            Dev Test Participant
          </button>
        </div>

        <p className="text-xs text-slate-400">
          Phase 2: Browser WebRTC + Backend Audio Ingestion (no AI voice agent
          active)
        </p>
      </div>

      {mode === "test" && (
        <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-xs text-amber-200">
          <p className="font-semibold">
            Development Connectivity Test Participant Mode
          </p>
          <p className="mt-1 text-amber-200/80">
            Use a second browser tab to test real two-way WebRTC audio. Mute one
            microphone or use headphones if testing two tabs on the same device
            to avoid acoustic feedback.
          </p>
          <div className="mt-3 grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block">
              <span className="text-[11px] font-medium text-amber-100">
                Target Call ID
              </span>
              <input
                type="text"
                value={joinCallId}
                onChange={(e) => setJoinCallId(e.target.value)}
                placeholder="call_xxxxxxxxxxxx"
                className="mt-1 w-full rounded-lg border border-amber-500/30 bg-slate-950 px-3 py-2 font-mono text-xs text-white focus:border-amber-400 focus:outline-none"
              />
            </label>
            <label className="block">
              <span className="text-[11px] font-medium text-amber-100">
                Test Participant Label
              </span>
              <input
                type="text"
                value={testParticipantName}
                onChange={(e) => setTestParticipantName(e.target.value)}
                className="mt-1 w-full rounded-lg border border-amber-500/30 bg-slate-950 px-3 py-2 text-xs text-white focus:border-amber-400 focus:outline-none"
              />
            </label>
          </div>
        </div>
      )}

      {mode === "primary" && (
        <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4">
          <label className="block max-w-sm">
            <span className="text-xs font-medium text-slate-300">
              Caller Display Name
            </span>
            <input
              type="text"
              value={callerName}
              onChange={(e) => setCallerName(e.target.value)}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-white focus:border-indigo-500 focus:outline-none"
            />
          </label>
        </div>
      )}

      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <CallControls
          mode={mode}
          callStatus={currentStatus}
          connectionState={liveKit.connectionState}
          isPublishingAudio={liveKit.isPublishingAudio}
          isMuted={liveKit.isMuted}
          busy={busy}
          participantRole={participantRole}
          onStartCall={() => void startPrimaryCall(callerName)}
          onJoinTestParticipant={() =>
            void joinAsTestParticipant(joinCallId, testParticipantName)
          }
          onToggleMute={() => void toggleMute()}
          onEndCall={() => void finishCall()}
        />

        {testTabUrl && mode === "primary" && (
          <div className="mt-4 flex flex-wrap items-center gap-3 border-t border-slate-800 pt-3 text-xs text-slate-300">
            <span>Second-tab connectivity test:</span>
            <a
              href={testTabUrl}
              target="_blank"
              rel="noreferrer"
              className="rounded border border-amber-500/40 bg-amber-500/15 px-2.5 py-1 font-medium text-amber-200 hover:bg-amber-500/25"
            >
              Open Test Participant Tab
            </a>
          </div>
        )}
      </div>

      {error && (
        <div
          role="alert"
          className="rounded-xl border border-rose-500/40 bg-rose-500/10 p-4 text-xs text-rose-200"
        >
          <p className="font-semibold">Call Error / Permission Feedback</p>
          <p className="mt-1">{error}</p>
        </div>
      )}

      <CallStatus
        callId={session?.call_id ?? null}
        roomName={session?.room_name ?? null}
        callStatus={currentStatus}
        connectionState={liveKit.connectionState}
        micPermission={liveKit.micPermission}
        isPublishingAudio={liveKit.isPublishingAudio}
        subscribedAudioCount={liveKit.subscribedAudioCount}
        isMuted={liveKit.isMuted}
        wsState={wsState}
        audioHealth={audioHealth}
      />

      <ParticipantStatus
        localIdentity={participantIdentity}
        sessionParticipants={session?.participants ?? []}
        remoteParticipants={liveKit.remoteParticipants}
      />

      <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
        <h3 className="text-sm font-semibold text-white">
          Lifecycle Events (WebSocket Control Plane)
        </h3>
        {events.length === 0 ? (
          <p className="mt-2 text-xs text-slate-400">
            No call lifecycle events recorded yet.
          </p>
        ) : (
          <ul className="mt-3 max-h-48 space-y-1.5 overflow-y-auto font-mono text-[11px] text-slate-300">
            {events.map((evt, index) => (
              <li
                key={`${evt.event}-${evt.timestamp ?? index}-${index}`}
                className="rounded border border-slate-800 bg-slate-950/60 px-2.5 py-1.5"
              >
                <span className="text-indigo-300">{evt.event}</span>
                {evt.timestamp && (
                  <span className="ml-2 text-slate-500">{evt.timestamp}</span>
                )}
              </li>
            ))}
          </ul>
        )}
      </div>

      {/* Container where LiveKit attaches subscribed remote <audio> elements */}
      <div
        ref={liveKit.audioContainerRef}
        data-testid="remote-audio-container"
        className="hidden"
      />
    </div>
  );
}
