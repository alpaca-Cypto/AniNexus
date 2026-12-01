import { AUTH_CHANGED_EVENT } from './authSignals';

const BASE_URL = '/api/v1';

// 简单的 fetch 封装
export const request = async <T>(endpoint: string, options: RequestInit = {}): Promise<T> => {
  const headers = {
    'Content-Type': 'application/json',
    ...options.headers,
  };

  // 2. 发起请求
  const response = await fetch(`${BASE_URL}${endpoint}`, {
    ...options,
    headers,
  });

  // 3. 统一处理 HTTP 错误
  if (!response.ok) {
    if (typeof window !== 'undefined' && endpoint.startsWith('/chat') &&
        (response.status === 401 || response.status === 409)) {
      window.dispatchEvent(new Event(AUTH_CHANGED_EVENT));
    }
    const errorData = await response.json().catch(() => ({})) as {
      detail?: string | Array<{ msg?: string }>;
    };
    const detail = Array.isArray(errorData.detail)
      ? errorData.detail
          .map((item) => item.msg?.replace(/^Value error,\s*/i, ''))
          .filter(Boolean)
          .join('；')
      : errorData.detail;
    throw new Error(detail || `请求失败: ${response.status}`);
  }

  // 4. 返回数据
  if (response.status === 204) return undefined as T;
  return response.json();
};
