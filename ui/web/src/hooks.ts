/**
 * React hooks for the Web UI.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { getToken } from './auth';
import type { WSEvent } from './types';

// --- WebSocket Hook ---

export interface UseWebSocketOptions {
  onEvent?: (event: WSEvent) => void;
}

export function useWebSocket({ onEvent }: UseWebSocketOptions = {}) {
  const [isConnected, setIsConnected] = useState(false);
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectTimeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // The latest handler, read at message time: a new `onEvent` identity must
  // not tear the socket down and open another one.
  const onEventRef = useRef(onEvent);
  onEventRef.current = onEvent;
  const closedRef = useRef(false);
  const reconnectAttemptRef = useRef(0);
  const maxReconnectDelay = 30000; // Max 30 seconds between reconnects

  const connect = useCallback(() => {
    if (closedRef.current) {
      return;
    }
    if (wsRef.current && wsRef.current.readyState <= WebSocket.OPEN) {
      return; // connecting or open
    }

    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const wsUrl = `${protocol}//${window.location.host}/api/ws`;

    try {
      // A browser WebSocket cannot set headers: the token goes as a subprotocol.
      const token = getToken();
      const ws = token ? new WebSocket(wsUrl, ['cactus', `cactus.token.${token}`]) : new WebSocket(wsUrl);
      wsRef.current = ws;

      ws.onopen = () => {
        console.log('[WebSocket] Connected');
        setIsConnected(true);
        reconnectAttemptRef.current = 0; // Reset reconnect attempts on successful connection
      };

      ws.onclose = (event) => {
        console.log('[WebSocket] Disconnected', event.code, event.reason);
        setIsConnected(false);
        wsRef.current = null;
        // Reconnect with exponential backoff, unless the component went away
        if (!closedRef.current) {
          const delay = Math.min(1000 * Math.pow(1.5, reconnectAttemptRef.current), maxReconnectDelay);
          reconnectAttemptRef.current++;
          console.log(`[WebSocket] Reconnecting in ${delay}ms (attempt ${reconnectAttemptRef.current})`);
          reconnectTimeoutRef.current = setTimeout(connect, delay);
        }
      };

      ws.onerror = (error) => {
        console.error('[WebSocket] Error', error);
      };

      ws.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data) as WSEvent;
          console.log('[WebSocket] Event received:', data.type, data.session_id);
          onEventRef.current?.(data);
        } catch (e) {
          console.warn('[WebSocket] Failed to parse message', e);
        }
      };
    } catch (e) {
      console.error('[WebSocket] Connection failed', e);
      // Retry connection with backoff
      const delay = Math.min(1000 * Math.pow(1.5, reconnectAttemptRef.current), maxReconnectDelay);
      reconnectAttemptRef.current++;
      reconnectTimeoutRef.current = setTimeout(connect, delay);
    }
  }, []);

  useEffect(() => {
    closedRef.current = false;
    connect();

    return () => {
      closedRef.current = true;
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current);
      }
      wsRef.current?.close();
      wsRef.current = null;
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
    try {
      const result = await Notification.requestPermission();
      setPermission(result);
      return result === 'granted';
    } catch {
      // Safari older versions use callback-based API
      return false;
    }
  }, []);

  const showNotification = useCallback(
    (title: string, body: string, onClick?: () => void) => {
      // Always try to show notification if permission is granted
      if (typeof Notification === 'undefined') {
        console.log('[Notification]', title, body);
        return;
      }
      
      if (Notification.permission !== 'granted') {
        console.log('[Notification blocked]', title, body);
        return;
      }
      
      try {
        const notification = new Notification(title, { 
          body, 
          requireInteraction: true,
          tag: `cactus-${Date.now()}`, // Unique tag to prevent notification stacking issues
          icon: '/favicon.ico',
        });
        
        if (onClick) {
          notification.onclick = () => {
            onClick();
            notification.close();
          };
        }
        
        // Auto-close after 30 seconds if not interacted with
        setTimeout(() => {
          try {
            notification.close();
          } catch {
            // Notification may already be closed
          }
        }, 30000);
      } catch (e) {
        console.error('[Notification error]', e);
      }
    },
    []
  );

  return { permission, requestPermission, showNotification };
}
