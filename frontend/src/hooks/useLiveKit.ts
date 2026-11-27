import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ConnectionState,
  LocalAudioTrack,
  Participant,
  RemoteParticipant,
  RemoteTrack,
  Room,
  RoomEvent,
  Track,
  createLocalAudioTrack,
} from "livekit-client";
import type {
  LiveKitConnectionState,
  MicPermissionStatus,
  RemoteAudioParticipant,
} from "../types/calls";

function mapConnectionState(state: ConnectionState): LiveKitConnectionState {
  switch (state) {
    case ConnectionState.Connected:
      return "connected";
    case ConnectionState.Connecting:
      return "connecting";
    case ConnectionState.Reconnecting:
      return "reconnecting";
    default:
      return "disconnected";
  }
}

function classifyMediaError(err: unknown): {
  status: MicPermissionStatus;
  message: string;
} {
  if (err instanceof Error) {
    if (err.name === "NotAllowedError" || err.name === "PermissionDeniedError") {
      return {
        status: "denied",
        message:
          "Microphone permission was denied. Allow microphone access in your browser and try again.",
      };
    }
    if (err.name === "NotFoundError" || err.name === "DevicesNotFoundError") {
      return {
        status: "unavailable",
        message:
          "No microphone device was found. Connect or enable an audio input device.",
      };
    }
    return { status: "error", message: err.message };
  }
  return {
    status: "error",
    message: "Unable to access microphone device",
  };
}

function summarizeRemoteParticipants(
  room: Room | null
): RemoteAudioParticipant[] {
  if (!room) {
    return [];
  }
  const participants: RemoteAudioParticipant[] = [];
  room.remoteParticipants.forEach((participant: RemoteParticipant) => {
    const audioPublications = Array.from(
      participant.audioTrackPublications.values()
    );
    const hasSubscribedAudio = audioPublications.some((pub) => pub.isSubscribed);
    const isMuted =
      audioPublications.length > 0 &&
      audioPublications.every((pub) => pub.isMuted);
    participants.push({
      identity: participant.identity,
      name: participant.name || participant.identity,
      isMuted,
      hasSubscribedAudio,
    });
  });
  return participants;
}

export interface ConnectRoomOptions {
  livekitUrl: string;
  token: string;
  onDisconnected?: () => void;
  onRoomError?: (message: string) => void;
  onLocalAudioPublished?: () => void;
}

export function useLiveKit() {
  const [connectionState, setConnectionState] =
    useState<LiveKitConnectionState>("disconnected");
  const [micPermission, setMicPermission] =
    useState<MicPermissionStatus>("unknown");
  const [isPublishingAudio, setIsPublishingAudio] = useState(false);
  const [publishedTrackSid, setPublishedTrackSid] = useState<string | null>(
    null
  );
  const [isMuted, setIsMuted] = useState(false);
  const [remoteParticipants, setRemoteParticipants] = useState<
    RemoteAudioParticipant[]
  >([]);
  const [subscribedAudioCount, setSubscribedAudioCount] = useState(0);
  const [mediaError, setMediaError] = useState<string | null>(null);

  const roomRef = useRef<Room | null>(null);
  const localTrackRef = useRef<LocalAudioTrack | null>(null);
  const audioContainerRef = useRef<HTMLDivElement | null>(null);

  const clearAttachedAudio = useCallback(() => {
    if (audioContainerRef.current) {
      audioContainerRef.current.innerHTML = "";
    }
    setSubscribedAudioCount(0);
  }, []);

  const refreshSubscribedCount = useCallback((room: Room | null) => {
    if (!room) {
      setSubscribedAudioCount(0);
      return;
    }
    let count = 0;
    room.remoteParticipants.forEach((participant) => {
      participant.audioTrackPublications.forEach((pub) => {
        if (pub.isSubscribed && pub.audioTrack) {
          count += 1;
        }
      });
    });
    setSubscribedAudioCount(count);
  }, []);

  const cleanupMedia = useCallback(async () => {
    const track = localTrackRef.current;
    const room = roomRef.current;

    localTrackRef.current = null;
    roomRef.current = null;

    if (track) {
      try {
        if (room) {
          await room.localParticipant.unpublishTrack(track);
        }
      } catch {
        // Ignore unpublish failures during teardown
      }
      try {
        track.stop();
      } catch {
        // Ignore track stop failures
      }
    }

    if (room) {
      try {
        await room.disconnect();
      } catch {
        // Ignore disconnect failures during teardown
      }
    }

    clearAttachedAudio();
    setIsPublishingAudio(false);
    setPublishedTrackSid(null);
    setIsMuted(false);
    setRemoteParticipants([]);
    setConnectionState("disconnected");
  }, [clearAttachedAudio]);

  const requestMicrophoneTrack =
    useCallback(async (): Promise<LocalAudioTrack> => {
      if (
        typeof navigator === "undefined" ||
        !navigator.mediaDevices ||
        !navigator.mediaDevices.getUserMedia
      ) {
        setMicPermission("unavailable");
        const message = "Browser microphone API (mediaDevices) is unavailable";
        setMediaError(message);
        throw new Error(message);
      }

      setMicPermission("prompting");
      setMediaError(null);

      try {
        const track = await createLocalAudioTrack({
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        });
        setMicPermission("granted");
        return track;
      } catch (err) {
        const classified = classifyMediaError(err);
        setMicPermission(classified.status);
        setMediaError(classified.message);
        throw new Error(classified.message);
      }
    }, []);

  const connectAndPublish = useCallback(
    async (
      track: LocalAudioTrack,
      {
        livekitUrl,
        token,
        onDisconnected,
        onRoomError,
        onLocalAudioPublished,
      }: ConnectRoomOptions
    ): Promise<void> => {
      await cleanupMedia();

      localTrackRef.current = track;
      const room = new Room({
        adaptiveStream: false,
        dynacast: false,
      });
      roomRef.current = room;

      const syncParticipants = () => {
        setRemoteParticipants(summarizeRemoteParticipants(room));
        refreshSubscribedCount(room);
      };

      room
        .on(RoomEvent.ConnectionStateChanged, (state: ConnectionState) => {
          setConnectionState(mapConnectionState(state));
        })
        .on(RoomEvent.ParticipantConnected, syncParticipants)
        .on(RoomEvent.ParticipantDisconnected, syncParticipants)
        .on(
          RoomEvent.TrackSubscribed,
          (remoteTrack: RemoteTrack, _pub, _participant: RemoteParticipant) => {
            if (remoteTrack.kind === Track.Kind.Audio) {
              const el = remoteTrack.attach();
              el.autoplay = true;
              el.dataset.lkTrackSid = remoteTrack.sid ?? "";
              audioContainerRef.current?.appendChild(el);
            }
            syncParticipants();
          }
        )
        .on(RoomEvent.TrackUnsubscribed, (remoteTrack: RemoteTrack) => {
          const detached = remoteTrack.detach();
          detached.forEach((node) => node.remove());
          syncParticipants();
        })
        .on(RoomEvent.TrackMuted, (_pub, participant: Participant) => {
          if (participant.isLocal) {
            setIsMuted(true);
          } else {
            syncParticipants();
          }
        })
        .on(RoomEvent.TrackUnmuted, (_pub, participant: Participant) => {
          if (participant.isLocal) {
            setIsMuted(false);
          } else {
            syncParticipants();
          }
        })
        .on(RoomEvent.Disconnected, () => {
          setConnectionState("disconnected");
          setIsPublishingAudio(false);
          setPublishedTrackSid(null);
          clearAttachedAudio();
          setRemoteParticipants([]);
          onDisconnected?.();
        });

      try {
        setConnectionState("connecting");
        await room.connect(livekitUrl, token);
        const publication = await room.localParticipant.publishTrack(track);
        setIsPublishingAudio(true);
        setPublishedTrackSid(publication.trackSid ?? null);
        setIsMuted(track.isMuted);
        onLocalAudioPublished?.();
        syncParticipants();
      } catch (err) {
        const message =
          err instanceof Error
            ? `LiveKit connection failed: ${err.message}`
            : "LiveKit connection failed";
        setMediaError(message);
        onRoomError?.(message);
        await cleanupMedia();
        throw new Error(message);
      }
    },
    [cleanupMedia, clearAttachedAudio, refreshSubscribedCount]
  );

  const toggleMute = useCallback(async (): Promise<boolean> => {
    const track = localTrackRef.current;
    if (!track) {
      throw new Error("No active microphone track to mute or unmute");
    }

    if (track.isMuted) {
      await track.unmute();
      setIsMuted(false);
      return false;
    }

    await track.mute();
    setIsMuted(true);
    return true;
  }, []);

  useEffect(() => {
    return () => {
      void cleanupMedia();
    };
  }, [cleanupMedia]);

  return useMemo(
    () => ({
      audioContainerRef,
      connectionState,
      micPermission,
      isPublishingAudio,
      publishedTrackSid,
      isMuted,
      remoteParticipants,
      subscribedAudioCount,
      mediaError,
      setMediaError,
      requestMicrophoneTrack,
      connectAndPublish,
      toggleMute,
      cleanupMedia,
    }),
    [
      connectionState,
      micPermission,
      isPublishingAudio,
      publishedTrackSid,
      isMuted,
      remoteParticipants,
      subscribedAudioCount,
      mediaError,
      requestMicrophoneTrack,
      connectAndPublish,
      toggleMute,
      cleanupMedia,
    ]
  );
}
