/**
 * React hooks for the Web UI.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import type { WSEvent } from './types';

// --- WebSocket Hook ---

export interface UseWebSocketOptions {
  onEvent?: (event: WSEvent) => void;
}

export function useWebSocket({ onEvent }: UseWebSocketOptions = {}) {
  const [isConnected, setIsConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const connect = useCallback(() => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      return;
    }

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${protocol}//${window.location.host}/api/ws`;

    try {
      const ws = new WebSocket(wsUrl);
      wsRef.current = ws;

      ws.onopen = () => {
        setIsConnected(true);
      };

      ws.onclose = () => {
        setIsConnected(false);
        // Reconnect after 3 seconds
        reconnectTimeoutRef.current = setTimeout(connect, 3000);
      };

      ws.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data) as WSEvent;
          onEvent?.(data);
        } catch {
          // Ignore non-JSON messages
        }
      };
    } catch {
      // Retry connection
      reconnectTimeoutRef.current = setTimeout(connect, 3000);
    }
  }, [onEvent]);

  useEffect(() => {
    connect();

    return () => {
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current);
      }
      wsRef.current?.close();
    };
  }, [connect]);

  const subscribe = useCallback((sessionId: string) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: 'subscribe', session_id: sessionId }));
    }
  }, []);

  const unsubscribe = useCallback((sessionId: string) => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: 'unsubscribe', session_id: sessionId }));
    }
  }, []);

  return { isConnected, subscribe, unsubscribe };
}

// --- Notifications Hook ---

export function useNotifications() {
  const [permission, setPermission] = useState<NotificationPermission | 'unsupported'>(
    typeof Notification !== 'undefined' ? Notification.permission : 'unsupported'
  );

  const requestPermission = useCallback(async () => {
    if (typeof Notification === 'undefined') {
      return false;
    }
    if (Notification.permission === 'granted') {
      return true;
    }
    if (Notification.permission === 'denied') {
      return false;
    }
    const result = await Notification.requestPermission();
    setPermission(result);
    return result === 'granted';
  }, []);

  const showNotification = useCallback(
    (title: string, body: string, onClick?: () => void) => {
      if (typeof Notification === 'undefined' || Notification.permission !== 'granted') {
        return;
      }
      const notification = new Notification(title, { body, requireInteraction: true });
      if (onClick) {
        notification.onclick = () => {
          onClick();
          notification.close();
        };
      }
    },
    []
  );

  return { permission, requestPermission, showNotification };
}
