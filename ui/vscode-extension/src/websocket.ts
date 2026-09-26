/**
 * WebSocket client for real-time events.
 */

import * as vscode from 'vscode';
import WebSocket from 'ws';
import type { WSEvent, PermissionRequestInfo } from './types';

export type EventHandler = (event: WSEvent) => void;

export class WebSocketClient {
  private ws: WebSocket | null = null;
  // A connect() waiting for the token: a second one then would open a second socket, and every event would arrive twice.
  private connecting = false;
  private disposed = false;
  private reconnectTimer: NodeJS.Timeout | null = null;
  private handlers: EventHandler[] = [];
  private subscriptions = new Set<string>();
  private reconnectAttempts = 0;
  private maxReconnectAttempts = 20;
  private baseReconnectInterval = 1000;
  private maxReconnectInterval = 30000;
  private outputChannel: vscode.OutputChannel | null = null;

  constructor(private readonly getToken: () => Promise<string | undefined>, private readonly getBaseUrl: () => string) {
    this.outputChannel = vscode.window.createOutputChannel('Cactus WebSocket');
  }

  private log(message: string): void {
    const timestamp = new Date().toISOString();
    this.outputChannel?.appendLine(`[${timestamp}] ${message}`);
  }

  private getWsUrl(): string {
    // The API client's address, checked there: one place decides where the token may go.
    return this.getBaseUrl().replace(/^http/, 'ws') + '/api/ws';
  }

  private getReconnectDelay(): number {
    // Exponential backoff with jitter
    const baseDelay = Math.min(
      this.baseReconnectInterval * Math.pow(1.5, this.reconnectAttempts),
      this.maxReconnectInterval
    );
    const jitter = Math.random() * 0.3 * baseDelay;
    return Math.floor(baseDelay + jitter);
  }

  async connect(): Promise<void> {
    if (this.disposed || this.connecting
        || this.ws?.readyState === WebSocket.OPEN || this.ws?.readyState === WebSocket.CONNECTING) {
      return;
    }

    const wsUrl = this.getWsUrl();
    this.log(`Connecting to ${wsUrl}`);
    let token: string | undefined;
    this.connecting = true;
    try {
      token = await this.getToken();
    } finally {
      this.connecting = false;
    }
    if (this.disposed) {
      return;
    }

    try {
      const socket = new WebSocket(wsUrl, token ? { headers: { Authorization: `Bearer ${token}` } } : {});
      this.ws = socket;

      socket.on('open', () => {
        this.log('Connected');
        this.reconnectAttempts = 0;
        // Re-subscribe to all sessions
        this.subscriptions.forEach((sessionId) => {
          this.log(`Re-subscribing to session ${sessionId}`);
          socket.send(JSON.stringify({ type: 'subscribe', session_id: sessionId }));
        });
      });

      socket.on('message', (data) => {
        try {
          const event = JSON.parse(data.toString()) as WSEvent;
          this.log(`Event received: ${event.type} for session ${event.session_id}`);
          this.handlers.forEach((handler) => {
            try {
              handler(event);
            } catch (e) {
              this.log(`Handler error: ${e}`);
            }
          });
        } catch (e) {
          this.log(`Failed to parse message: ${e}`);
        }
      });

      socket.on('close', (code, reason) => {
        this.log(`Disconnected: code=${code}, reason=${reason?.toString() || 'none'}`);
        // A socket reconnect() or disconnect() replaced: the current one is not this.
        if (this.ws === socket) {
          this.ws = null;
          this.scheduleReconnect();
        }
      });

      socket.on('error', (error) => {
        this.log(`Error: ${error.message}`);
        // Error handling - reconnect will happen on close
      });
    } catch (e) {
      this.log(`Connection failed: ${e}`);
      this.scheduleReconnect();
    }
  }

  private scheduleReconnect(): void {
    if (this.reconnectTimer) {
      return;
    }

    if (this.reconnectAttempts >= this.maxReconnectAttempts) {
      this.log(`Max reconnect attempts (${this.maxReconnectAttempts}) reached, giving up`);
      return;
    }

    const delay = this.getReconnectDelay();
    this.reconnectAttempts++;
    this.log(`Scheduling reconnect in ${delay}ms (attempt ${this.reconnectAttempts}/${this.maxReconnectAttempts})`);
    
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.connect();
    }, delay);
  }

  disconnect(): void {
    this.log('Disconnecting');
    this.disposed = true;
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.ws?.close();
    this.ws = null;
    this.outputChannel?.dispose();
  }

  subscribe(sessionId: string): void {
    this.subscriptions.add(sessionId);
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.log(`Subscribing to session ${sessionId}`);
      this.ws.send(JSON.stringify({ type: 'subscribe', session_id: sessionId }));
    }
  }

  unsubscribe(sessionId: string): void {
    this.subscriptions.delete(sessionId);
    if (this.ws?.readyState === WebSocket.OPEN) {
      this.log(`Unsubscribing from session ${sessionId}`);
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

  /** Force a reconnect (e.g., after server restart) */
  reconnect(): void {
    this.log('Forcing reconnect');
    this.reconnectAttempts = 0;
    if (this.ws) {
      this.ws.close();
      this.ws = null;
    }
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    this.connect();
  }
}
