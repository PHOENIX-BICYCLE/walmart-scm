import type {
  Config,
  EventItem,
  HealthStatus,
  Message,
  Obj,
  Reply,
  RiskItem,
  Role,
  Session,
  TowerRow,
} from './types';

export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

async function parseError(res: Response): Promise<ApiError> {
  let detail: unknown = undefined;
  let message = `请求失败 (${res.status})`;
  try {
    const contentType = res.headers.get('content-type') || '';
    if (contentType.includes('application/json')) {
      const body = (await res.json()) as { detail?: unknown; message?: string };
      detail = body.detail ?? body;
      if (typeof body.detail === 'string') {
        message = body.detail;
      } else if (body.detail && typeof body.detail === 'object') {
        const d = body.detail as Record<string, unknown>;
        if (typeof d.message === 'string') {
          message = d.message;
        } else if (res.status === 423) {
          message = '目标批次已锁单，系统已保护生产数量不被覆盖 (423)';
        } else {
          message = JSON.stringify(d);
        }
      } else if (typeof body.message === 'string') {
        message = body.message;
      }
    } else {
      const text = await res.text();
      if (text) message = text.slice(0, 240);
    }
  } catch {
    // ignore parse failure
  }
  return new ApiError(res.status, message, detail);
}

async function requestJson<T>(
  url: string,
  role: Role | null,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  if (role) {
    headers.set('X-Role', role);
  }
  if (
    init.body &&
    !(init.body instanceof FormData) &&
    !headers.has('Content-Type')
  ) {
    headers.set('Content-Type', 'application/json');
  }
  const res = await fetch(url, { ...init, headers });
  if (!res.ok) {
    throw await parseError(res);
  }
  return (await res.json()) as T;
}

export function getHealth(): Promise<HealthStatus> {
  return requestJson<HealthStatus>('/health', null, { method: 'GET' });
}

export function getBriefing(role: Role): Promise<Reply> {
  return requestJson<Reply>(
    `/api/agent/briefing?role=${encodeURIComponent(role)}`,
    role,
    { method: 'GET' },
  );
}

export function getSessions(role: Role): Promise<{ sessions: Session[] }> {
  return requestJson<{ sessions: Session[] }>(
    `/api/agent/sessions?role=${encodeURIComponent(role)}`,
    role,
    { method: 'GET' },
  );
}

export function getSessionDetail(
  role: Role,
  sessionId: string,
): Promise<{ session: Session; messages: Message[] }> {
  return requestJson<{ session: Session; messages: Message[] }>(
    `/api/agent/sessions/${encodeURIComponent(sessionId)}?role=${encodeURIComponent(role)}`,
    role,
    { method: 'GET' },
  );
}

export function sendChat(
  role: Role,
  sessionId: string,
  message: string,
  attachmentId?: string,
): Promise<Reply> {
  const payload: Obj = {
    session_id: sessionId,
    role,
    message,
  };
  if (attachmentId) {
    payload.attachment_id = attachmentId;
  }
  return requestJson<Reply>('/api/agent/chat', role, {
    method: 'POST',
    body: JSON.stringify(payload),
  });
}

export function sendAction(
  role: Role,
  sessionId: string,
  action: string,
  payload: Obj,
): Promise<Reply> {
  return requestJson<Reply>('/api/agent/action', role, {
    method: 'POST',
    body: JSON.stringify({
      session_id: sessionId,
      role,
      action,
      payload,
    }),
  });
}

export function uploadFile(
  role: Role,
  sessionId: string,
  file: File,
  batchId?: number | string,
  message?: string,
): Promise<Reply> {
  const form = new FormData();
  form.append('file', file);
  form.append('session_id', sessionId);
  form.append('role', role);
  if (batchId !== undefined && batchId !== null && String(batchId).trim() !== '') {
    form.append('batch_id', String(batchId).trim());
  }
  if (message && message.trim() !== '') {
    form.append('message', message.trim());
  }
  return requestJson<Reply>('/api/agent/upload', role, {
    method: 'POST',
    body: form,
  });
}

export function getLlmConfig(role: Role): Promise<Config> {
  return requestJson<Config>('/api/agent/llm-config', role, { method: 'GET' });
}

export function saveLlmConfig(
  role: Role,
  body: {
    mode: 'local' | 'external';
    base_url: string;
    model: string;
    api_key?: string;
  },
): Promise<Config> {
  return requestJson<Config>('/api/agent/llm-config', role, {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function getCoreEvents(role: Role): Promise<EventItem[]> {
  return requestJson<EventItem[]>('/api/core/events', role, { method: 'GET' });
}

export function getCoreTower(role: Role): Promise<TowerRow[]> {
  return requestJson<TowerRow[]>('/api/core/tower', role, { method: 'GET' });
}

export function getCoreRisks(role: Role): Promise<RiskItem[]> {
  return requestJson<RiskItem[]>('/api/core/risks', role, { method: 'GET' });
}

function extractFilename(disposition: string | null, fallback: string): string {
  if (!disposition) return fallback;
  const utf8Match = disposition.match(/filename\*=UTF-8''([^;]+)/i);
  if (utf8Match?.[1]) {
    try {
      return decodeURIComponent(utf8Match[1].replace(/["']/g, ''));
    } catch {
      return utf8Match[1];
    }
  }
  const plainMatch = disposition.match(/filename=([^;]+)/i);
  if (plainMatch?.[1]) {
    return plainMatch[1].trim().replace(/^["']|["']$/g, '');
  }
  return fallback;
}

export async function downloadWithRole(
  role: Role,
  url: string,
  options?: {
    method?: 'GET' | 'POST';
    body?: Obj;
    fallbackFilename?: string;
  },
): Promise<string> {
  const method = options?.method ?? 'GET';
  const headers: Record<string, string> = {
    'X-Role': role,
  };
  const init: RequestInit = { method, headers };
  if (method === 'POST' && options?.body !== undefined) {
    headers['Content-Type'] = 'application/json';
    init.body = JSON.stringify(options.body);
  }
  const res = await fetch(url, init);
  if (!res.ok) {
    throw await parseError(res);
  }
  const blob = await res.blob();
  const fallback =
    options?.fallbackFilename ||
    (url.includes('csv') ? 'export.csv' : 'export.xlsx');
  const filename = extractFilename(
    res.headers.get('content-disposition'),
    fallback,
  );
  const blobUrl = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = blobUrl;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(blobUrl), 1500);
  return filename;
}
