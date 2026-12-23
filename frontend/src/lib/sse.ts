import type { Me, StepEvent, TurnResult } from "./types";

/**
 * 与后端通信。
 *
 * 身份完全靠 HttpOnly 会话 cookie：请求里**不带 user_id**，
 * 后端从 cookie 判断「你是谁」，客户端传什么都没用。
 */

export class UnauthorizedError extends Error {
  constructor() {
    super("登录已失效，请重新登录");
    this.name = "UnauthorizedError";
  }
}

async function readError(res: Response): Promise<string> {
  const text = await res.text().catch(() => "");
  try {
    const j = JSON.parse(text) as { detail?: unknown };
    if (typeof j.detail === "string") return j.detail;
  } catch {
    /* 不是 JSON，按原文返回 */
  }
  return text.slice(0, 200);
}

/**
 * 消费后端的 SSE 流。
 *
 * 后端每条消息形如 `data: {"event": "step"|"result", "data": {...}}`。
 * 用 fetch + ReadableStream 而不是 EventSource：EventSource 只支持 GET，
 * 而提问要带 JSON body（问题里可能含换行和引号）。
 */
export async function streamTurn(
  path: "/api/chat" | "/api/confirm",
  body: Record<string, unknown>,
  onStep: (step: StepEvent) => void,
  signal?: AbortSignal,
): Promise<TurnResult> {
  const res = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    credentials: "same-origin",
    signal,
  });

  if (res.status === 401) throw new UnauthorizedError();
  if (!res.ok) {
    throw new Error(`请求失败（HTTP ${res.status}）：${await readError(res)}`);
  }
  if (!res.body) {
    throw new Error("响应没有可读流");
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let result: TurnResult | null = null;

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    // SSE 以空行分隔事件；最后一段可能不完整，留在 buffer 里等下一块
    const chunks = buffer.split("\n\n");
    buffer = chunks.pop() ?? "";

    for (const chunk of chunks) {
      const line = chunk
        .split("\n")
        .find((l) => l.startsWith("data: "));
      if (!line) continue;
      let payload: { event: string; data: unknown };
      try {
        payload = JSON.parse(line.slice(6));
      } catch {
        continue; // 半包或脏数据，跳过而不是让整轮失败
      }
      if (payload.event === "step") {
        onStep(payload.data as StepEvent);
      } else if (payload.event === "result") {
        result = payload.data as TurnResult;
      }
    }
  }

  if (!result) {
    throw new Error("连接中断，没有收到完整结果");
  }
  return result;
}

export async function fetchJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, { credentials: "same-origin", ...init });
  if (res.status === 401) throw new UnauthorizedError();
  if (!res.ok) {
    throw new Error(`HTTP ${res.status}：${await readError(res)}`);
  }
  return (await res.json()) as T;
}

export const api = {
  // --- 身份 ---
  me: () => fetchJson<Me>("/api/me"),
  login: (userId: string, password: string) =>
    fetchJson<{ ok: boolean }>("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_id: userId, password }),
    }),
  logout: () => fetchJson<{ ok: boolean }>("/api/logout", { method: "POST" }),

  // --- 我的数据 ---
  state: (threadId: string) =>
    fetchJson<import("./types").AccountState>(
      `/api/state?thread_id=${encodeURIComponent(threadId)}`,
    ),
  forgetMemory: (key: string) =>
    fetchJson<{ ok: boolean }>(`/api/memory/${encodeURIComponent(key)}`, {
      method: "DELETE",
    }),

  // --- 历史会话 ---
  threads: () => fetchJson<import("./types").ThreadBrief[]>("/api/threads"),
  threadMessages: (threadId: string) =>
    fetchJson<{ thread_id: string; messages: import("./types").ChatMessage[] }>(
      `/api/threads/${encodeURIComponent(threadId)}/messages`,
    ),

  // --- 仅调试模式（EXPOSE_TRACE=1）存在，客户版调用会 404 ---
  users: () => fetchJson<import("./types").UserInfo[]>("/api/users"),
  cases: () => fetchJson<import("./types").CaseGroup[]>("/api/cases"),
  reset: () => fetchJson<{ ok: boolean; reset_at: string }>("/api/reset", { method: "POST" }),
  debugSwitch: (userId: string) =>
    fetchJson<{ ok: boolean }>("/api/debug/switch", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_id: userId }),
    }),
};
