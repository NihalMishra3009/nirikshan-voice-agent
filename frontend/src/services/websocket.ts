import type { CallLifecycleEvent } from "../types/calls";

const API_BASE_URL =
  import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000";

function toWebSocketUrl(baseHttpUrl: string): string {
  if (baseHttpUrl.startsWith("https://")) {
    return `wss://${baseHttpUrl.slice("https://".length)}`;
  }
  if (baseHttpUrl.startsWith("http://")) {
    return `ws://${baseHttpUrl.slice("http://".length)}`;
  }
  return baseHttpUrl;
}

export interface CallSocketHandlers {
  onEvent: (event: CallLifecycleEvent) => void;
  onError?: (message: string) => void;
  onClose?: () => void;
}

export class CallWebSocketClient {
  private socket: WebSocket | null = null;

  connect(
    callId: string,
    participantIdentity: string,
    handlers: CallSocketHandlers
  ): Promise<void> {
    this.disconnect();

    const wsBase = toWebSocketUrl(API_BASE_URL);
    const url = `${wsBase}/api/v1/ws/calls/${encodeURIComponent(
      callId
    )}?participant_identity=${encodeURIComponent(participantIdentity)}`;

    return new Promise((resolve, reject) => {
      const ws = new WebSocket(url);
      this.socket = ws;
      let opened = false;

      ws.onopen = () => {
        opened = true;
        resolve();
      };

      ws.onmessage = (event) => {
        try {
          const parsed = JSON.parse(String(event.data)) as CallLifecycleEvent;
          handlers.onEvent(parsed);
        } catch {
          handlers.onError?.("Received malformed event payload from server");
        }
      };

      ws.onerror = () => {
        const message = "Application WebSocket connection error";
        handlers.onError?.(message);
        if (!opened) {
          reject(new Error(message));
        }
      };

      ws.onclose = () => {
        if (this.socket === ws) {
          this.socket = null;
        }
        handlers.onClose?.();
      };
    });
  }

  sendEvent(event: string, data?: Record<string, unknown>): void {
    if (this.socket && this.socket.readyState === WebSocket.OPEN) {
      this.socket.send(JSON.stringify({ event, data: data ?? {} }));
    }
  }

  disconnect(): void {
    if (this.socket) {
      try {
        this.socket.close();
      } catch {
        // Ignore close errors during teardown
      }
      this.socket = null;
    }
  }
}
