import { useCallback, useEffect, useRef, useState } from "react";
import {
  createCall,
  endCall,
  getCall,
  getCallAudioHealth,
  joinTestParticipant,
  listActiveCalls,
  startCall,
} from "../services/calls";
import { CallWebSocketClient } from "../services/websocket";
import type {
  CallAudioHealth,
  CallLifecycleEvent,
  CallSession,
  CallStatus,
  ParticipantRole,
  WebSocketConnectionState,
} from "../types/calls";
import { useLiveKit } from "./useLiveKit";

export function useCallSession() {
  const [session, setSession] = useState<CallSession | null>(null);
  const [audioHealth, setAudioHealth] = useState<CallAudioHealth | null>(null);
  const [activeCalls, setActiveCalls] = useState<CallSession[]>([]);
  const [participantIdentity, setParticipantIdentity] = useState<string | null>(
    null
  );
  const [participantRole, setParticipantRole] =
    useState<ParticipantRole | null>(null);
  const [wsState, setWsState] =
    useState<WebSocketConnectionState>("disconnected");
  const [events, setEvents] = useState<CallLifecycleEvent[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const wsRef = useRef<CallWebSocketClient | null>(null);
  const activeCallIdRef = useRef<string | null>(null);
  const liveKit = useLiveKit();
  const cleanupMedia = liveKit.cleanupMedia;

  const appendEvent = useCallback((evt: CallLifecycleEvent) => {
    setEvents((prev) => [evt, ...prev].slice(0, 30));
  }, []);

  const refreshActiveCalls = useCallback(async () => {
    try {
      const result = await listActiveCalls();
      setActiveCalls(result.calls);
    } catch {
      // Ignore background refresh errors when backend is unavailable
    }
  }, []);

  const refreshAudioHealth = useCallback(async (callId: string) => {
    try {
      const health = await getCallAudioHealth(callId);
      if (activeCallIdRef.current === callId || activeCallIdRef.current === null) {
        setAudioHealth(health);
      }
    } catch {
      // Ignore transient audio-health fetch errors without disrupting active media
    }
  }, []);

  const connectWebSocket = useCallback(
    async (callId: string, identity: string) => {
      if (!wsRef.current) {
        wsRef.current = new CallWebSocketClient();
      }
      setWsState("connecting");
      await wsRef.current.connect(callId, identity, {
        onEvent: (evt) => {
          appendEvent(evt);
          if (evt.event === "call.snapshot" && evt.data) {
            setSession(evt.data as unknown as CallSession);
            void refreshAudioHealth(callId);
            return;
          }
          if (evt.event === "audio.state_changed" || evt.event === "call.audio.published") {
            void refreshAudioHealth(callId);
            return;
          }
          if (
            evt.event === "call.active" ||
            evt.event === "call.completed" ||
            evt.event === "call.failed" ||
            evt.event === "call.ending" ||
            evt.event === "call.participant.joined" ||
            evt.event === "call.participant.left" ||
            evt.event === "call.muted" ||
            evt.event === "call.unmuted"
          ) {
            void getCall(callId)
              .then((updated) => setSession(updated))
              .catch(() => {});
            void refreshAudioHealth(callId);

            if (evt.event === "call.completed" || evt.event === "call.failed") {
              wsRef.current?.disconnect();
              setWsState("disconnected");
              void cleanupMedia().catch(() => {
                // Ignore LiveKit media teardown errors during terminal cleanup
              });
            }
          }
        },
        onError: (msg) => {
          setWsState("error");
          setError(msg);
        },
        onClose: () => {
          setWsState((prev) => (prev === "error" ? "error" : "disconnected"));
        },
      });
      setWsState("connected");
    },
    [appendEvent, cleanupMedia, refreshAudioHealth]
  );

  const startPrimaryCall = useCallback(
    async (participantName = "Operator Browser") => {
      setBusy(true);
      setError(null);
      setEvents([]);
      setSession(null);
      setAudioHealth(null);
      let createdCallId: string | null = null;

      try {
        const created = await createCall(participantName);
        createdCallId = created.call_id;
        activeCallIdRef.current = created.call_id;
        setSession(created);
        setParticipantIdentity(created.primary_identity);
        setParticipantRole("primary");

        // Request microphone permission before connecting to LiveKit.
        const micTrack = await liveKit.requestMicrophoneTrack();

        let started;
        try {
          started = await startCall(created.call_id, participantName);
        } catch (err) {
          micTrack.stop();
          throw err;
        }

        await connectWebSocket(started.call_id, started.participant_identity);

        await liveKit.connectAndPublish(micTrack, {
          livekitUrl: started.livekit_url,
          token: started.token,
          onDisconnected: () => {
            wsRef.current?.sendEvent("call.participant.left");
          },
          onRoomError: (msg) => {
            wsRef.current?.sendEvent("call.failed", { message: msg });
          },
          onLocalAudioPublished: () => {
            wsRef.current?.sendEvent("call.audio.published");
          },
        });

        wsRef.current?.sendEvent("call.participant.joined");
        const updated = await getCall(started.call_id);
        setSession(updated);
        await refreshAudioHealth(started.call_id);
        await refreshActiveCalls();
      } catch (err) {
        const message =
          err instanceof Error ? err.message : "Failed to start call";
        setError(message);
        if (createdCallId) {
          try {
            const latest = await getCall(createdCallId);
            setSession(latest);
          } catch {
            // Keep existing session state
          }
        }
      } finally {
        setBusy(false);
      }
    },
    [connectWebSocket, liveKit, refreshActiveCalls, refreshAudioHealth]
  );

  const joinAsTestParticipant = useCallback(
    async (callId: string, participantName = "Test Participant (Dev)") => {
      const trimmedId = callId.trim();
      if (!trimmedId) {
        setError("Enter a Call ID to join as the test participant.");
        return;
      }

      setBusy(true);
      setError(null);
      setEvents([]);
      setAudioHealth(null);

      try {
        const micTrack = await liveKit.requestMicrophoneTrack();

        let joined;
        try {
          joined = await joinTestParticipant(trimmedId, participantName);
        } catch (err) {
          micTrack.stop();
          throw err;
        }

        activeCallIdRef.current = joined.call_id;
        setParticipantIdentity(joined.participant_identity);
        setParticipantRole("test_participant");

        await connectWebSocket(joined.call_id, joined.participant_identity);

        await liveKit.connectAndPublish(micTrack, {
          livekitUrl: joined.livekit_url,
          token: joined.token,
          onDisconnected: () => {
            wsRef.current?.sendEvent("call.participant.left");
          },
          onRoomError: (msg) => {
            wsRef.current?.sendEvent("call.failed", { message: msg });
          },
          onLocalAudioPublished: () => {
            wsRef.current?.sendEvent("call.audio.published");
          },
        });

        wsRef.current?.sendEvent("call.participant.joined");
        const updated = await getCall(joined.call_id);
        setSession(updated);
        await refreshAudioHealth(joined.call_id);
      } catch (err) {
        const message =
          err instanceof Error
            ? err.message
            : "Failed to join call as test participant";
        setError(message);
      } finally {
        setBusy(false);
      }
    },
    [connectWebSocket, liveKit, refreshAudioHealth]
  );

  const toggleMute = useCallback(async () => {
    setError(null);
    try {
      const mutedNow = await liveKit.toggleMute();
      wsRef.current?.sendEvent(mutedNow ? "call.muted" : "call.unmuted");
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Failed to toggle microphone mute"
      );
    }
  }, [liveKit]);

  const finishCall = useCallback(async () => {
    setBusy(true);
    setError(null);
    const callId = activeCallIdRef.current;

    try {
      await liveKit.cleanupMedia();
      if (callId) {
        if (participantRole === "test_participant") {
          wsRef.current?.sendEvent("call.participant.left");
          const updated = await getCall(callId);
          setSession(updated);
        } else {
          const ended = await endCall(callId, "user_requested");
          setSession(ended);
        }
        await refreshAudioHealth(callId);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to end call");
    } finally {
      wsRef.current?.disconnect();
      setWsState("disconnected");
      if (participantRole !== "test_participant") {
        activeCallIdRef.current = null;
      }
      await refreshActiveCalls();
      setBusy(false);
    }
  }, [liveKit, participantRole, refreshActiveCalls, refreshAudioHealth]);

  useEffect(() => {
    const callId = session?.call_id;
    const status = session?.status;
    if (!callId || !status || status === "COMPLETED" || status === "FAILED" || status === "CREATED") {
      return;
    }
    const timer = window.setInterval(() => {
      void refreshAudioHealth(callId);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [refreshAudioHealth, session?.call_id, session?.status]);

  useEffect(() => {
    void refreshActiveCalls();
    const handleUnload = () => {
      void cleanupMedia();
      wsRef.current?.disconnect();
    };
    window.addEventListener("beforeunload", handleUnload);
    return () => {
      window.removeEventListener("beforeunload", handleUnload);
      wsRef.current?.disconnect();
    };
  }, [cleanupMedia, refreshActiveCalls]);

  const currentStatus: CallStatus | "IDLE" = session?.status ?? "IDLE";

  return {
    session,
    audioHealth,
    currentStatus,
    activeCalls,
    participantIdentity,
    participantRole,
    wsState,
    events,
    busy,
    error: error || liveKit.mediaError,
    liveKit,
    refreshActiveCalls,
    startPrimaryCall,
    joinAsTestParticipant,
    toggleMute,
    finishCall,
  };
}
