import type {
  CallAudioHealth,
  CallListResponse,
  CallSession,
  JoinTestParticipantResponse,
  StartCallResponse,
} from "../types/calls";

const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";

interface BackendErrorEnvelope {
  error?: {
    code?: string;
    message?: string;
  };
}

async function requestJson<T>(
  path: string,
  options?: RequestInit
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
        ...options?.headers,
      },
      ...options,
    });
  } catch (err) {
    throw new Error(
      err instanceof Error
        ? `Backend unreachable: ${err.message}`
        : "Backend API is unreachable"
    );
  }

  if (!response.ok) {
    let message = `Request failed with HTTP ${response.status}`;
    try {
      const parsed = (await response.json()) as BackendErrorEnvelope;
      if (parsed.error?.message) {
        message = parsed.error.message;
      }
    } catch {
      // Ignore non-JSON error body
    }
    throw new Error(message);
  }

  return (await response.json()) as T;
}

export function createCall(participantName = "Operator Browser"): Promise<CallSession> {
  return requestJson<CallSession>("/api/v1/calls", {
    method: "POST",
    body: JSON.stringify({ participant_name: participantName }),
  });
}

export function startCall(
  callId: string,
  participantName?: string
): Promise<StartCallResponse> {
  return requestJson<StartCallResponse>(`/api/v1/calls/${callId}/start`, {
    method: "POST",
    body: JSON.stringify(
      participantName ? { participant_name: participantName } : {}
    ),
  });
}

export function joinTestParticipant(
  callId: string,
  participantName = "Test Participant (Dev)"
): Promise<JoinTestParticipantResponse> {
  return requestJson<JoinTestParticipantResponse>(
    `/api/v1/calls/${callId}/test-participant`,
    {
      method: "POST",
      body: JSON.stringify({ participant_name: participantName }),
    }
  );
}

export function endCall(callId: string, reason?: string): Promise<CallSession> {
  return requestJson<CallSession>(`/api/v1/calls/${callId}/end`, {
    method: "POST",
    body: JSON.stringify(reason ? { reason } : {}),
  });
}

export function getCall(callId: string): Promise<CallSession> {
  return requestJson<CallSession>(`/api/v1/calls/${callId}`);
}

export function listActiveCalls(): Promise<CallListResponse> {
  return requestJson<CallListResponse>("/api/v1/calls");
}

export function getCallAudioHealth(callId: string): Promise<CallAudioHealth> {
  return requestJson<CallAudioHealth>(`/api/v1/calls/${callId}/audio-health`);
}
