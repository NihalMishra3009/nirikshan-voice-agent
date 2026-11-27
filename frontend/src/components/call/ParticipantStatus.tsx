import type {
  ParticipantInfo,
  RemoteAudioParticipant,
} from "../../types/calls";

interface ParticipantStatusProps {
  localIdentity: string | null;
  sessionParticipants: ParticipantInfo[];
  remoteParticipants: RemoteAudioParticipant[];
}

export function ParticipantStatus({
  localIdentity,
  sessionParticipants,
  remoteParticipants,
}: ParticipantStatusProps) {
  const remoteMap = new Map(
    remoteParticipants.map((item) => [item.identity, item])
  );

  return (
    <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-5">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-semibold text-white">
          Participant Connections
        </h3>
        <span className="text-xs text-slate-400">
          Remote LiveKit peers: {remoteParticipants.length}
        </span>
      </div>

      {sessionParticipants.length === 0 && remoteParticipants.length === 0 ? (
        <p className="mt-3 text-xs text-slate-400">
          No participants connected yet. Start a call or join as a test
          participant.
        </p>
      ) : (
        <ul className="mt-3 space-y-2">
          {sessionParticipants.map((participant) => {
            const isLocal = participant.identity === localIdentity;
            const liveRemote = remoteMap.get(participant.identity);
            const isConnected = isLocal
              ? participant.connected
              : Boolean(liveRemote) || participant.connected;

            return (
              <li
                key={participant.identity}
                className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs"
              >
                <div>
                  <span className="font-medium text-white">
                    {participant.name}
                  </span>
                  {isLocal && (
                    <span className="ml-2 rounded bg-indigo-500/20 px-1.5 py-0.5 text-[10px] font-medium text-indigo-300">
                      You
                    </span>
                  )}
                  {participant.role === "test_participant" && (
                    <span className="ml-2 rounded bg-amber-500/20 px-1.5 py-0.5 text-[10px] font-medium text-amber-300">
                      Connectivity Test Participant
                    </span>
                  )}
                  <p className="mt-0.5 font-mono text-[11px] text-slate-500">
                    {participant.identity}
                  </p>
                </div>

                <div className="flex items-center gap-2">
                  {liveRemote && (
                    <span className="rounded bg-emerald-500/15 px-2 py-0.5 text-[11px] text-emerald-300">
                      {liveRemote.hasSubscribedAudio
                        ? "Audio Subscribed"
                        : "Connected"}
                    </span>
                  )}
                  <span
                    className={`rounded px-2 py-0.5 text-[11px] ${
                      isConnected
                        ? "bg-emerald-500/15 text-emerald-300"
                        : "bg-slate-800 text-slate-400"
                    }`}
                  >
                    {isConnected ? "connected" : "disconnected"}
                  </span>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
