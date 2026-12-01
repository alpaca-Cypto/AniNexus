import { AUTH_CHANGED_EVENT } from "@/services/account";
import { request } from "@/services/client";
import type { Message, ReplySubject, Session } from "@/stores/useChatStore";
import { useApiStore } from "@/store/useApiStore";

interface PromptConfig { persona: string; tone: string; rules: string; }
interface ChatMessage { role: string; content: string; }
interface StreamEvent { type: string; data: Record<string, unknown>; }

interface ChatWithBackendOptions {
  messages: ChatMessage[];
  provider: string;
  model?: string;
  temperature?: number;
  prompt_config?: PromptConfig;
  thread_id: string;
  reference_subject_ids?: number[];
  userId: number;
  signal: AbortSignal;
  onMessageChunk?: (chunk: string) => void;
  onProgress?: (label: string) => void;
  onError?: (error: string) => void;
  onComplete?: (turnId: string, subjects: ReplySubject[]) => void;
}

const DEFAULT_ENDPOINTS: Record<string, string> = {
  openai: 'https://api.openai.com/v1',
  google: 'https://generativelanguage.googleapis.com/v1beta/openai',
  deepseek: 'https://api.deepseek.com',
  moonshot: 'https://api.moonshot.cn/v1',
  qwen: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
  zhipu: 'https://open.bigmodel.cn/api/paas/v4',
  minimax: 'https://api.minimax.chat/v1',
  yi: 'https://api.lingyiwanwu.com/v1',
  stepfun: 'https://api.stepfun.com/v1',
  ollama: 'http://localhost:11434/v1',
  groq: 'https://api.groq.com/openai/v1',
  perplexity: 'https://api.perplexity.ai',
  mistral: 'https://api.mistral.ai/v1',
};

function parseSSE(text: string): StreamEvent[] {
  const events: StreamEvent[] = [];
  let type = "message";
  let data = "";
  for (const line of text.split("\n")) {
    if (line.startsWith("event:")) type = line.slice(6).trim();
    else if (line.startsWith("data:")) data += line.slice(5).trim();
    else if (!line && data) {
      try { events.push({ type, data: JSON.parse(data) as Record<string, unknown> }); } catch { /* Ignore malformed server events. */ }
      type = "message"; data = "";
    }
  }
  return events;
}

export async function chatWithBackend({
  messages, provider, model = "gpt-3.5-turbo", temperature = 0.7,
  prompt_config, thread_id, reference_subject_ids, userId, signal, onMessageChunk, onProgress, onError, onComplete,
}: ChatWithBackendOptions) {
  const providers = useApiStore.getState().config as Record<string, { apiKey?: string; endpoint?: string }>;
  const config = providers[provider] as { apiKey?: string; endpoint?: string; proxyUrl?: string } | undefined;
  const endpoint = config?.proxyUrl || config?.endpoint || DEFAULT_ENDPOINTS[provider] || '';

  const response = await fetch("/api/v1/chat", {
    method: "POST",
    signal,
    headers: {
      "Content-Type": "application/json",
      "X-Chat-User-Id": String(userId),
      "X-Api-Key": config?.apiKey || '',
      "X-Provider-Endpoint": endpoint,
    },
    body: JSON.stringify({ messages, provider, model, temperature, prompt_config, thread_id, reference_subject_ids }),
  });
  if (!response.ok) {
    if (response.status === 401 || response.status === 409) window.dispatchEvent(new Event(AUTH_CHANGED_EVENT));
    const error = await response.json().catch(() => null) as { detail?: string } | null;
    throw new Error(error?.detail || `聊天请求失败: ${response.status}`);
  }
  if (!response.body) throw new Error("聊天服务没有返回内容");

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let streamError = '';
  let completedTurnId: string | undefined;
  let subjects: ReplySubject[] = [];
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let boundary = buffer.indexOf("\n\n");
    while (boundary !== -1) {
      const eventText = buffer.slice(0, boundary + 2);
      buffer = buffer.slice(boundary + 2);
      for (const event of parseSSE(eventText)) {
        if (event.type === "message_chunk" && typeof event.data.content === "string") onMessageChunk?.(event.data.content);
        if (event.type === "tool_start" && typeof event.data.label === "string") onProgress?.(event.data.label);
        if (event.type === "tool_end") onProgress?.("正在整理回答");
        if (event.type === "done" && typeof event.data.turn_id === "string") {
          completedTurnId = event.data.turn_id;
          if (Array.isArray(event.data.subjects)) subjects = event.data.subjects;
        }
        if (event.type === "error" && typeof event.data.detail === "string") {
          streamError = event.data.detail;
          onError?.(streamError);
        }
      }
      boundary = buffer.indexOf("\n\n");
    }
  }
  if (streamError) throw new Error(streamError);
  if (!completedTurnId) throw new Error("回答传输意外中断，请重试");
  onComplete?.(completedTurnId, subjects);
}

function chatRequest<T>(path: string, userId: number, options: RequestInit = {}) {
  return request<T>(`/chat${path}`, {
    ...options,
    cache: 'no-store',
    headers: { 'X-Chat-User-Id': String(userId) },
  });
}

export const chatSessions = {
  list: (userId: number, signal: AbortSignal) =>
    chatRequest<{ threads: Session[] }>('/threads', userId, { signal }),
  create: (userId: number, signal: AbortSignal) =>
    chatRequest<Session>('/threads', userId, { method: 'POST', signal }),
  history: (userId: number, threadId: string, signal: AbortSignal) =>
    chatRequest<{ messages: Message[] }>(`/history?details=true&thread_id=${encodeURIComponent(threadId)}`, userId, { signal }),
  rename: (userId: number, threadId: string, title: string, signal: AbortSignal) =>
    chatRequest<Session>(`/threads/${encodeURIComponent(threadId)}`, userId, {
      method: 'PATCH', signal, body: JSON.stringify({ title }),
    }),
  remove: (userId: number, threadId: string, signal: AbortSignal) =>
    chatRequest<void>(`/threads/${encodeURIComponent(threadId)}`, userId, { method: 'DELETE', signal }),
  removeTurn: (userId: number, threadId: string, turnId: string, signal: AbortSignal) =>
    chatRequest<void>(`/threads/${encodeURIComponent(threadId)}/turns/${encodeURIComponent(turnId)}`, userId, {
      method: 'DELETE', signal,
    }),
};
