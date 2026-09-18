/**
 * WebSocket client for real-time events.
 */

import * as vscode from 'vscode';
import WebSocket from 'ws';
import type { WSEvent, PermissionRequestInfo } from './types';

export type EventHandler = (event: WSEvent) => void;

export class WebSocketClient {
  private ws: WebSocket | null = null;
  private reconnectTimer: NodeJS.Timeout | null = null;
  private handlers: EventHandler[] = [];
  private subscriptions = new Set<string>();
  private reconnectAttempts = 0;
  private maxReconnectAttempts = 10;
  private reconnectInterval = 3000;

  constructor() {}

  private getWsUrl(): string {
    const config = vscode.workspace.getConfiguration('claudeSession');
    const apiUrl = config.get('apiUrl', 'http://127.0.0.1:8420');
    return apiUrl.replace(/^http/, 'ws') + '/api/ws';
  }

  connect(): void {
    if (this.ws?.readyState === WebSocket.OPEN) {
      return;
    }

    try {
      this.ws = new WebSocket(this.getWsUrl());

      this.ws.on('open', () => {
        this.reconnectAttempts = 0;
        // Re-subscribe to all sessions
        this.subscriptions.forEach((sessionId) => {
          this.ws?.send(JSON.stringify({ type: 'subscribe', session_id: sessionId }));
        });
      });

      this.ws.on('message', (data) => {
        try {
          const event = JSON.parse(data.toString()) as WSEvent;
          this.handlers.forEach((handler) => {
            try {
              handler(event);
            } catch {
              // Ignore handler errors
            }
          });
        } catch {
          // Ignore non-JSON messages
        }
      });

      this.ws.on('close', () => {
        this.scheduleReconnect();
      });

      this.ws.on('error', () => {
        // Error handling - reconnect will happen on close
      });
    } catch {
      this.scheduleReconnect();
    }
  }

  private scheduleReconnect(): void {
    if (this.reconnectTimer) {
      return;
    }

    if (this.reconnectAttempts >= this.maxReconnectAttempts) {
      return;
    }

    this.reconnectAttempts++;
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.connect();
    }, this.reconnectInterval);
  }

  disconnect(): void {
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.ws?.close();
    this.ws = null;
  }

  subscribe(sessionId: string): void {
    this.subscriptions.add(sessionId);
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type: 'subscribe', session_id: sessionId }));
    }
  }

  unsubscribe(sessionId: string): void {
    this.subscriptions.delete(sessionId);
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify({ type: 'unsubscribe', session_id: sessionId }));
    }
  }

  onEvent(handler: EventHandler): vscode.Disposable {
    this.handlers.push(handler);
    return new vscode.Disposable(() => {
      const index = this.handlers.indexOf(handler);
      if (index >= 0) {
        this.handlers.splice(index, 1);
      }
    });
  }

  get isConnected(): boolean {
    return this.ws?.readyState === WebSocket.OPEN;
  }
}
