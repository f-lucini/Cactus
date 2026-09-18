/**
 * WebSocket hook for real-time events from the API.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import type { WSEvent } from '../types';

export interface UseWebSocketOptions {
  url: string;
  sessionId?: string;
  onEvent?: (event: WSEvent) => void;
  reconnectInterval?: number;
  maxReconnectAttempts?: number;
}

export interface UseWebSocketReturn {
  isConnected: boolean;
  lastEvent: WSEvent | null;
  subscribe: (sessionId: string) => void;
  unsubscribe: (sessionId: string) => void;
  error: Error | null;
}

export function useWebSocket({
  url,
  sessionId,
  onEvent,
  reconnectInterval = 3000,
  maxReconnectAttempts = 10,
}: UseWebSocketOptions): UseWebSocketReturn {
  const [isConnected, setIsConnected] = useState(false);
  const [lastEvent, setLastEvent] = useState<WSEvent | null>(null);
  const [error, setError] = useState<Error | null>(null);
  
  const wsRef = useRef<WebSocket | null>(null);
  const reconnectAttemptsRef = useRef(0);
  const reconnectTimeoutRef = useRef<NodeJS.Timeout | null>(null);
  const subscribedSessionsRef = useRef<Set<string>>(new Set());

  const connect = useCallback(() => {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      return;
    }

    try {
      const ws = new WebSocket(url);
      wsRef.current = ws;

      ws.onopen = () => {
        setIsConnected(true);
        setError(null);
        reconnectAttemptsRef.current = 0;

        // Re-subscribe to all sessions
        subscribedSessionsRef.current.forEach((id) => {
          ws.send(JSON.stringify({ type: 'subscribe', session_id: id }));
        });
      };

      ws.onclose = () => {
        setIsConnected(false);

        // Attempt to reconnect
        if (reconnectAttemptsRef.current < maxReconnectAttempts) {
          reconnectAttemptsRef.current++;
          reconnectTimeoutRef.current = setTimeout(connect, reconnectInterval);
        } else {
          setError(new Error('Max reconnection attempts reached'));
        }
      };

      ws.onerror = () => {
        setError(new Error('WebSocket connection error'));
      };

      ws.onmessage = (event) => {
        try {
          const data = JSON.parse(event.data) as WSEvent;
          setLastEvent(data);
          onEvent?.(data);
        } catch {
          // Ignore non-JSON messages (like pong)
        }
      };
    } catch (e) {
      setError(e instanceof Error ? e : new Error('Failed to connect'));
    }
  }, [url, onEvent, reconnectInterval, maxReconnectAttempts]);

  const subscribe = useCallback((id: string) => {
    subscribedSessionsRef.current.add(id);
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: 'subscribe', session_id: id }));
    }
  }, []);

  const unsubscribe = useCallback((id: string) => {
    subscribedSessionsRef.current.delete(id);
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: 'unsubscribe', session_id: id }));
    }
  }, []);

  // Connect on mount
  useEffect(() => {
    connect();

    return () => {
      if (reconnectTimeoutRef.current) {
        clearTimeout(reconnectTimeoutRef.current);
      }
      wsRef.current?.close();
    };
  }, [connect]);

  // Auto-subscribe to sessionId if provided
  useEffect(() => {
    if (sessionId) {
      subscribe(sessionId);
      return () => unsubscribe(sessionId);
    }
  }, [sessionId, subscribe, unsubscribe]);

  // Keep-alive ping
  useEffect(() => {
    const interval = setInterval(() => {
      if (wsRef.current?.readyState === WebSocket.OPEN) {
        wsRef.current.send(JSON.stringify({ type: 'ping' }));
      }
    }, 30000);

    return () => clearInterval(interval);
  }, []);

  return {
    isConnected,
    lastEvent,
    subscribe,
    unsubscribe,
    error,
  };
}
