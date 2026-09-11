import type { ApiClient } from "../api/client";
import type { RunEvent } from "../types";

export interface WsHandlers {
  onRunCreated?: (msg: { run_id: string; session_id: string }) => void;
  onRunEvent?: (runId: string, e: RunEvent) => void;
  onError?: (msg: unknown) => void;
  onOpen?: () => void;
  onClose?: () => void;
}

/**
 * 全功能 WebSocket 客户端（/v1/ws）。首帧鉴权，之后可 message.create /
 * run.subscribe / approval.decide。SSE 已能满足纯观测；此客户端供需要
 * 双向能力的场景（如后台实时操作）。
 */
export class RunSocket {
  private ws?: WebSocket;
  private pingTimer?: ReturnType<typeof setInterval>;

  constructor(
    private api: ApiClient,
    private tenantId: string,
    private handlers: WsHandlers,
  ) {}

  connect() {
    const httpUrl = this.api.url("/v1/ws");
    const wsUrl = httpUrl.replace(/^http/, "ws");
    const ws = new WebSocket(wsUrl);
    this.ws = ws;

    ws.onopen = () => {
      this.send({ type: "auth", token: this.api.accessToken(), tenant_id: this.tenantId });
      this.pingTimer = setInterval(() => this.send({ type: "ping" }), 25000);
      this.handlers.onOpen?.();
    };
    ws.onmessage = (ev) => {
      let msg: Record<string, unknown>;
      try {
        msg = JSON.parse(ev.data);
      } catch {
        return;
      }
      switch (msg.type) {
        case "run.created":
          this.handlers.onRunCreated?.(msg as never);
          break;
        case "run.event":
          this.handlers.onRunEvent?.(
            msg.run_id as string,
            { seq: msg.seq as number, type: msg.event as never, data: msg.data },
          );
          break;
        case "error":
          this.handlers.onError?.(msg);
          break;
      }
    };
    ws.onclose = () => {
      if (this.pingTimer) clearInterval(this.pingTimer);
      this.handlers.onClose?.();
    };
  }

  private send(obj: unknown) {
    if (this.ws?.readyState === WebSocket.OPEN) this.ws.send(JSON.stringify(obj));
  }

  createMessage(payload: { workspace_id: string; session_id?: string; content: string }) {
    this.send({ type: "message.create", ...payload });
  }
  subscribeRun(runId: string) {
    this.send({ type: "run.subscribe", run_id: runId });
  }
  decideApproval(approvalId: string, approve: boolean) {
    this.send({ type: "approval.decide", approval_id: approvalId, approve });
  }
  close() {
    this.ws?.close();
  }
}
