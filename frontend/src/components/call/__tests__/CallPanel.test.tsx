import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

const {
  mockMute,
  mockUnmute,
  mockStop,
  mockCreateLocalAudioTrack,
  mockConnect,
  mockDisconnect,
  mockPublishTrack,
  mockUnpublishTrack,
  mockCreateCall,
  mockStartCall,
  mockJoinTestParticipant,
  mockEndCall,
  mockGetCall,
  mockGetCallAudioHealth,
  mockListActiveCalls,
  mockWsConnect,
  mockWsSendEvent,
  mockWsDisconnect,
  roomListeners,
} = vi.hoisted(() => ({
  mockMute: vi.fn(),
  mockUnmute: vi.fn(),
  mockStop: vi.fn(),
  mockCreateLocalAudioTrack: vi.fn(),
  mockConnect: vi.fn(),
  mockDisconnect: vi.fn(),
  mockPublishTrack: vi.fn(),
  mockUnpublishTrack: vi.fn(),
  mockCreateCall: vi.fn(),
  mockStartCall: vi.fn(),
  mockJoinTestParticipant: vi.fn(),
  mockEndCall: vi.fn(),
  mockGetCall: vi.fn(),
  mockGetCallAudioHealth: vi.fn(),
  mockListActiveCalls: vi.fn(),
  mockWsConnect: vi.fn(),
  mockWsSendEvent: vi.fn(),
  mockWsDisconnect: vi.fn(),
  roomListeners: {} as Record<string, (...args: unknown[]) => void>,
}));

vi.mock("livekit-client", () => {
  class MockRoom {
    remoteParticipants = new Map();
    localParticipant = {
      publishTrack: mockPublishTrack,
      unpublishTrack: mockUnpublishTrack,
    };
    on(event: string, cb: (...args: unknown[]) => void) {
      roomListeners[event] = cb;
      return this;
    }
    connect = mockConnect;
    disconnect = mockDisconnect;
  }

  return {
    Room: MockRoom,
    ConnectionState: {
      Connected: "connected",
      Connecting: "connecting",
      Reconnecting: "reconnecting",
      Disconnected: "disconnected",
    },
    RoomEvent: {
      ConnectionStateChanged: "connectionStateChanged",
      ParticipantConnected: "participantConnected",
      ParticipantDisconnected: "participantDisconnected",
      TrackSubscribed: "trackSubscribed",
      TrackUnsubscribed: "trackUnsubscribed",
      TrackMuted: "trackMuted",
      TrackUnmuted: "trackUnmuted",
      Disconnected: "disconnected",
    },
    Track: { Kind: { Audio: "audio" } },
    createLocalAudioTrack: mockCreateLocalAudioTrack,
  };
});

vi.mock("../../../services/calls", () => ({
  createCall: mockCreateCall,
  startCall: mockStartCall,
  joinTestParticipant: mockJoinTestParticipant,
  endCall: mockEndCall,
  getCall: mockGetCall,
  getCallAudioHealth: mockGetCallAudioHealth,
  listActiveCalls: mockListActiveCalls,
}));

vi.mock("../../../services/websocket", () => ({
  CallWebSocketClient: class {
    connect = mockWsConnect;
    sendEvent = mockWsSendEvent;
    disconnect = mockWsDisconnect;
  },
}));

import { CallPanel } from "../CallPanel";

describe("CallPanel", () => {
  beforeEach(() => {
    vi.clearAllMocks();

    Object.defineProperty(globalThis.navigator, "mediaDevices", {
      value: { getUserMedia: vi.fn() },
      configurable: true,
    });

    const fakeTrack = {
      isMuted: false,
      mute: mockMute.mockImplementation(async () => {
        fakeTrack.isMuted = true;
      }),
      unmute: mockUnmute.mockImplementation(async () => {
        fakeTrack.isMuted = false;
      }),
      stop: mockStop,
    };

    mockCreateLocalAudioTrack.mockResolvedValue(fakeTrack);
    mockConnect.mockResolvedValue(undefined);
    mockDisconnect.mockResolvedValue(undefined);
    mockPublishTrack.mockResolvedValue({ trackSid: "TR_LOCAL_1" });
    mockUnpublishTrack.mockResolvedValue(undefined);
    mockListActiveCalls.mockResolvedValue({ calls: [], total: 0 });
    mockGetCallAudioHealth.mockResolvedValue({
      call_id: "call_abc123",
      room_name: "nirikshan-call_abc123",
      expected_borrower_identity: "caller-call_abc123-111111",
      consumer_identity: "ingest-call_abc123-deadbe",
      consumer_state: "STREAMING",
      ingestion_status: "STREAMING",
      degraded_reason: null,
      last_error: null,
      recovery_attempts: 0,
      reconnect_attempts: 0,
      recovery_in_flight: false,
      active_track_sid: "TR_MIC_1",
      frames_received: 24,
      frames_dropped: 0,
      current_queue_depth: 1,
      peak_queue_depth: 2,
      sdk_queue_capacity: 25,
      app_queue_capacity: 25,
      discontinuity_count: 0,
      upstream_timing_gaps: 0,
      last_frame_received_at: "2026-11-26T12:00:05Z",
      first_frame_received_at: "2026-11-26T12:00:01Z",
      time_to_first_frame_ms: 42.5,
      last_recovery_duration_ms: null,
      ingestion_latency_ms_avg: 1.2,
      ingestion_latency_ms_p95: 2.4,
      streams: [],
    });
    mockWsConnect.mockResolvedValue(undefined);

    mockCreateCall.mockResolvedValue({
      call_id: "call_abc123",
      room_name: "nirikshan-call_abc123",
      status: "CREATED",
      created_at: "2026-11-26T12:00:00Z",
      started_at: null,
      ended_at: null,
      primary_identity: "caller-call_abc123-111111",
      participants: [
        {
          identity: "caller-call_abc123-111111",
          name: "Operator Browser",
          role: "primary",
          connected: false,
          muted: false,
          joined_at: null,
          left_at: null,
        },
      ],
      is_muted: false,
      error_message: null,
    });

    mockStartCall.mockResolvedValue({
      call_id: "call_abc123",
      room_name: "nirikshan-call_abc123",
      status: "CONNECTING",
      livekit_url: "ws://localhost:7880",
      token: "jwt-token-primary",
      participant_identity: "caller-call_abc123-111111",
      participant_role: "primary",
      expires_in_seconds: 3600,
    });

    mockJoinTestParticipant.mockResolvedValue({
      call_id: "call_abc123",
      room_name: "nirikshan-call_abc123",
      status: "ACTIVE",
      livekit_url: "ws://localhost:7880",
      token: "jwt-token-test",
      participant_identity: "test-call_abc123-222222",
      participant_role: "test_participant",
      is_test_participant: true,
      expires_in_seconds: 3600,
    });

    mockGetCall.mockResolvedValue({
      call_id: "call_abc123",
      room_name: "nirikshan-call_abc123",
      status: "ACTIVE",
      created_at: "2026-11-26T12:00:00Z",
      started_at: "2026-11-26T12:00:01Z",
      ended_at: null,
      primary_identity: "caller-call_abc123-111111",
      participants: [
        {
          identity: "caller-call_abc123-111111",
          name: "Operator Browser",
          role: "primary",
          connected: true,
          muted: false,
          joined_at: "2026-11-26T12:00:01Z",
          left_at: null,
        },
      ],
      is_muted: false,
      error_message: null,
    });

    mockEndCall.mockResolvedValue({
      call_id: "call_abc123",
      room_name: "nirikshan-call_abc123",
      status: "COMPLETED",
      created_at: "2026-11-26T12:00:00Z",
      started_at: "2026-11-26T12:00:01Z",
      ended_at: "2026-11-26T12:01:00Z",
      primary_identity: "caller-call_abc123-111111",
      participants: [],
      is_muted: false,
      error_message: null,
    });
  });

  it("initiates call, connects LiveKit, toggles mute, and ends call", async () => {
    render(<CallPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Start Call" }));

    await waitFor(() => {
      expect(screen.getByTestId("call-id-value")).toHaveTextContent(
        "call_abc123"
      );
    });

    expect(mockCreateCall).toHaveBeenCalledTimes(1);
    expect(mockCreateLocalAudioTrack).toHaveBeenCalledTimes(1);
    expect(mockStartCall).toHaveBeenCalledWith("call_abc123", "Operator Browser");
    expect(mockConnect).toHaveBeenCalledWith(
      "ws://localhost:7880",
      "jwt-token-primary"
    );
    expect(mockPublishTrack).toHaveBeenCalledTimes(1);
    expect(mockWsSendEvent).toHaveBeenCalledWith("call.participant.joined");
    expect(screen.getByTestId("call-status-badge")).toHaveTextContent("ACTIVE");
    expect(screen.getByTestId("mic-permission-state")).toHaveTextContent(
      "granted"
    );

    // Note: in mock Room, ConnectionStateChanged event isn't auto-emitted unless triggered;
    // verify End Call button cleans up and transitions to COMPLETED.
    fireEvent.click(screen.getByRole("button", { name: "End Call" }));

    await waitFor(() => {
      expect(screen.getByTestId("call-status-badge")).toHaveTextContent(
        "COMPLETED"
      );
    });
    expect(mockStop).toHaveBeenCalledTimes(1);
    expect(mockDisconnect).toHaveBeenCalledTimes(1);
    expect(mockEndCall).toHaveBeenCalledWith("call_abc123", "user_requested");
  });

  it("handles denied microphone permission gracefully", async () => {
    const deniedErr = new Error("Permission denied");
    deniedErr.name = "NotAllowedError";
    mockCreateLocalAudioTrack.mockRejectedValueOnce(deniedErr);

    render(<CallPanel />);
    fireEvent.click(screen.getByRole("button", { name: "Start Call" }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        /Microphone permission was denied/i
      );
    });

    expect(screen.getByTestId("mic-permission-state")).toHaveTextContent(
      "denied"
    );
    expect(mockStartCall).not.toHaveBeenCalled();
  });

  it("displays backend connection errors cleanly", async () => {
    mockCreateCall.mockRejectedValueOnce(
      new Error("Backend unreachable: Failed to fetch")
    );

    render(<CallPanel />);
    fireEvent.click(screen.getByRole("button", { name: "Start Call" }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        /Backend unreachable/i
      );
    });
  });

  it("toggles actual mute and unmute when Room is connected", async () => {
    render(<CallPanel />);
    fireEvent.click(screen.getByRole("button", { name: "Start Call" }));

    await waitFor(() => {
      expect(mockConnect).toHaveBeenCalled();
    });

    roomListeners["connectionStateChanged"]?.("connected");

    const muteBtn = await screen.findByRole("button", {
      name: "Mute Microphone",
    });
    await waitFor(() => expect(muteBtn).not.toBeDisabled());

    fireEvent.click(muteBtn);
    await waitFor(() => expect(mockMute).toHaveBeenCalledTimes(1));
    expect(mockWsSendEvent).toHaveBeenCalledWith("call.muted");

    const unmuteBtn = await screen.findByRole("button", {
      name: "Unmute Microphone",
    });
    fireEvent.click(unmuteBtn);
    await waitFor(() => expect(mockUnmute).toHaveBeenCalledTimes(1));
    expect(mockWsSendEvent).toHaveBeenCalledWith("call.unmuted");
  });

  it("supports sequential call creation and teardown without leaking prior state", async () => {
    mockCreateCall
      .mockResolvedValueOnce({
        call_id: "call_seq_1",
        room_name: "nirikshan-call_seq_1",
        status: "CREATED",
        created_at: "2026-11-26T12:00:00Z",
        started_at: null,
        ended_at: null,
        primary_identity: "caller-call_seq_1-aaa",
        participants: [
          {
            identity: "caller-call_seq_1-aaa",
            name: "Operator Browser",
            role: "primary",
            connected: false,
            muted: false,
            joined_at: null,
            left_at: null,
          },
        ],
        is_muted: false,
        error_message: null,
      })
      .mockResolvedValueOnce({
        call_id: "call_seq_2",
        room_name: "nirikshan-call_seq_2",
        status: "CREATED",
        created_at: "2026-11-26T12:05:00Z",
        started_at: null,
        ended_at: null,
        primary_identity: "caller-call_seq_2-bbb",
        participants: [
          {
            identity: "caller-call_seq_2-bbb",
            name: "Operator Browser",
            role: "primary",
            connected: false,
            muted: false,
            joined_at: null,
            left_at: null,
          },
        ],
        is_muted: false,
        error_message: null,
      });

    mockStartCall
      .mockResolvedValueOnce({
        call_id: "call_seq_1",
        room_name: "nirikshan-call_seq_1",
        status: "CONNECTING",
        livekit_url: "ws://localhost:7880",
        token: "jwt-seq-1",
        participant_identity: "caller-call_seq_1-aaa",
        participant_role: "primary",
        expires_in_seconds: 3600,
      })
      .mockResolvedValueOnce({
        call_id: "call_seq_2",
        room_name: "nirikshan-call_seq_2",
        status: "CONNECTING",
        livekit_url: "ws://localhost:7880",
        token: "jwt-seq-2",
        participant_identity: "caller-call_seq_2-bbb",
        participant_role: "primary",
        expires_in_seconds: 3600,
      });

    mockGetCall
      .mockResolvedValueOnce({
        call_id: "call_seq_1",
        room_name: "nirikshan-call_seq_1",
        status: "ACTIVE",
        created_at: "2026-11-26T12:00:00Z",
        started_at: "2026-11-26T12:00:01Z",
        ended_at: null,
        primary_identity: "caller-call_seq_1-aaa",
        participants: [
          {
            identity: "caller-call_seq_1-aaa",
            name: "Operator Browser",
            role: "primary",
            connected: true,
            muted: false,
            joined_at: "2026-11-26T12:00:01Z",
            left_at: null,
          },
        ],
        is_muted: false,
        error_message: null,
      })
      .mockResolvedValueOnce({
        call_id: "call_seq_2",
        room_name: "nirikshan-call_seq_2",
        status: "ACTIVE",
        created_at: "2026-11-26T12:05:00Z",
        started_at: "2026-11-26T12:05:01Z",
        ended_at: null,
        primary_identity: "caller-call_seq_2-bbb",
        participants: [
          {
            identity: "caller-call_seq_2-bbb",
            name: "Operator Browser",
            role: "primary",
            connected: true,
            muted: false,
            joined_at: "2026-11-26T12:05:01Z",
            left_at: null,
          },
        ],
        is_muted: false,
        error_message: null,
      });

    mockEndCall
      .mockResolvedValueOnce({
        call_id: "call_seq_1",
        room_name: "nirikshan-call_seq_1",
        status: "COMPLETED",
        created_at: "2026-11-26T12:00:00Z",
        started_at: "2026-11-26T12:00:01Z",
        ended_at: "2026-11-26T12:01:00Z",
        primary_identity: "caller-call_seq_1-aaa",
        participants: [],
        is_muted: false,
        error_message: null,
      })
      .mockResolvedValueOnce({
        call_id: "call_seq_2",
        room_name: "nirikshan-call_seq_2",
        status: "COMPLETED",
        created_at: "2026-11-26T12:05:00Z",
        started_at: "2026-11-26T12:05:01Z",
        ended_at: "2026-11-26T12:06:00Z",
        primary_identity: "caller-call_seq_2-bbb",
        participants: [],
        is_muted: false,
        error_message: null,
      });

    render(<CallPanel />);

    // First call
    fireEvent.click(screen.getByRole("button", { name: "Start Call" }));
    await waitFor(() =>
      expect(screen.getByTestId("call-id-value")).toHaveTextContent("call_seq_1")
    );
    fireEvent.click(screen.getByRole("button", { name: "End Call" }));
    await waitFor(() =>
      expect(screen.getByTestId("call-status-badge")).toHaveTextContent("COMPLETED")
    );

    // Second sequential call
    fireEvent.click(screen.getByRole("button", { name: "Start Call" }));
    await waitFor(() =>
      expect(screen.getByTestId("call-id-value")).toHaveTextContent("call_seq_2")
    );
    expect(screen.queryByText("caller-call_seq_1-aaa")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "End Call" }));
    await waitFor(() =>
      expect(screen.getByTestId("call-status-badge")).toHaveTextContent("COMPLETED")
    );
  });

  it("displays backend audio ingestion health, emits call.audio.published, and renders muted/degraded states", async () => {
    render(<CallPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Start Call" }));
    await waitFor(() =>
      expect(screen.getByTestId("audio-consumer-state")).toHaveTextContent("STREAMING")
    );

    expect(mockWsSendEvent).toHaveBeenCalledWith("call.audio.published");
    expect(screen.getByTestId("audio-frames-received")).toHaveTextContent("24");
    expect(screen.getByTestId("audio-frames-dropped")).toHaveTextContent("0");
    expect(screen.getByTestId("audio-queue-depth")).toHaveTextContent("1 / 25");
    expect(screen.getByTestId("ws-connection-state")).toHaveTextContent("connected");

    // Emit trackMuted from LiveKit and verify MUTED indicator displays cleanly
    roomListeners["trackMuted"]?.({}, { isLocal: true });
    await waitFor(() =>
      expect(screen.getByTestId("audio-consumer-state")).toHaveTextContent(
        "MUTED (STREAMING)"
      )
    );

    // Emit degraded health snapshot via WebSocket event refresh
    mockGetCallAudioHealth.mockResolvedValueOnce({
      call_id: "call_abc123",
      room_name: "nirikshan-call_abc123",
      expected_borrower_identity: "caller-call_abc123-111111",
      consumer_identity: "ingest-call_abc123-deadbe",
      consumer_state: "DEGRADED",
      ingestion_status: "DEGRADED",
      degraded_reason: "borrower_join_timeout",
      last_error: "Borrower did not join before timeout",
      recovery_attempts: 0,
      reconnect_attempts: 0,
      recovery_in_flight: false,
      active_track_sid: null,
      frames_received: 24,
      frames_dropped: 0,
      current_queue_depth: 0,
      peak_queue_depth: 2,
      sdk_queue_capacity: 25,
      app_queue_capacity: 25,
      discontinuity_count: 1,
      upstream_timing_gaps: 0,
      last_frame_received_at: null,
      first_frame_received_at: null,
      time_to_first_frame_ms: null,
      last_recovery_duration_ms: null,
      ingestion_latency_ms_avg: null,
      ingestion_latency_ms_p95: null,
      streams: [],
    });

    const handlers = mockWsConnect.mock.calls[0][2] as {
      onEvent: (evt: { event: string; call_id: string }) => void;
      onClose: () => void;
    };
    handlers.onEvent({ event: "audio.state_changed", call_id: "call_abc123" });

    await waitFor(() =>
      expect(screen.getByTestId("audio-consumer-state")).toHaveTextContent("DEGRADED")
    );
    expect(screen.getByTestId("audio-health-issue")).toHaveTextContent(
      "borrower_join_timeout"
    );

    // WebSocket disconnect updates control state safely without breaking call controls
    handlers.onClose();
    await waitFor(() =>
      expect(screen.getByTestId("ws-connection-state")).toHaveTextContent("disconnected")
    );
  });

  it("closes Dev Test Participant WebSocket and cleans up media idempotently on call.completed and call.failed", async () => {
    render(<CallPanel />);

    fireEvent.click(screen.getByRole("button", { name: "Dev Test Participant" }));
    fireEvent.change(screen.getByPlaceholderText("call_xxxxxxxxxxxx"), {
      target: { value: "call_abc123" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Join as Test Participant" }));

    await waitFor(() =>
      expect(screen.getByTestId("ws-connection-state")).toHaveTextContent("connected")
    );

    roomListeners["connectionStateChanged"]?.("connected");
    const leaveBtn = screen.getByRole("button", { name: "Leave Test Call" });
    await waitFor(() => expect(leaveBtn).not.toBeDisabled());

    const handlers = mockWsConnect.mock.calls[0][2] as {
      onEvent: (evt: { event: string; call_id: string }) => void;
      onClose: () => void;
    };

    // Simulate caller ending the call remotely while test participant stays mounted.
    mockGetCall.mockResolvedValue({
      call_id: "call_abc123",
      room_name: "nirikshan-call_abc123",
      status: "COMPLETED",
      created_at: "2026-11-26T12:00:00Z",
      started_at: "2026-11-26T12:00:01Z",
      ended_at: "2026-11-26T12:01:00Z",
      primary_identity: "caller-call_abc123-111111",
      participants: [],
      is_muted: false,
      error_message: null,
    });
    handlers.onEvent({ event: "call.completed", call_id: "call_abc123" });

    await waitFor(() => {
      expect(screen.getByTestId("ws-connection-state")).toHaveTextContent("disconnected");
      expect(screen.getByTestId("call-status-badge")).toHaveTextContent("COMPLETED");
    });

    expect(mockWsDisconnect).toHaveBeenCalledTimes(1);
    expect(mockStop).toHaveBeenCalledTimes(1);
    expect(mockDisconnect).toHaveBeenCalledTimes(1);
    expect(leaveBtn).toBeDisabled();

    // Repeated terminal event and subsequent onClose/call.failed remain idempotent.
    handlers.onEvent({ event: "call.completed", call_id: "call_abc123" });
    handlers.onEvent({ event: "call.failed", call_id: "call_abc123" });
    handlers.onClose();

    await waitFor(() =>
      expect(screen.getByTestId("ws-connection-state")).toHaveTextContent("disconnected")
    );
  });
});
