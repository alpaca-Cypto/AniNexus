import { request } from './client';

import { AUTH_CHANGED_EVENT, AUTH_SIGNAL_KEY } from './authSignals';
export { AUTH_CHANGED_EVENT, AUTH_SIGNAL_KEY } from './authSignals';

export function notifyAuthChanged(user: AccountUser | null) {
  window.dispatchEvent(new CustomEvent(AUTH_CHANGED_EVENT, { detail: user }));
  try {
    localStorage.setItem(AUTH_SIGNAL_KEY, crypto.randomUUID?.() ?? String(Date.now()));
  } catch {
    // The current tab has already received the event.
  }
}

export interface AccountUser {
  id: number;
  username: string;
  created_at: string;
  is_owner: boolean;
}

export interface CaptchaChallenge {
  captcha_id: string;
  image_data_url: string;
  expires_in: number;
}

export interface AuthResult {
  user: AccountUser;
}

export interface Credentials {
  username: string;
  password: string;
  captcha_id: string;
  captcha_code: string;
}

export interface RegisterCredentials extends Credentials {
  invite_code: string;
}

export interface CollectionExport {
  format: string;
  username: string;
  exported_at: string;
  collections: unknown[];
}

export interface GeneratedInvites {
  codes: string[];
  expires_at: string;
}

export const accountService = {
  createInvites: (count: number, days: number) => request<GeneratedInvites>('/auth/invite-codes', {
    method: 'POST',
    body: JSON.stringify({ count, days }),
  }),
  config: () => request<{ invite_required: boolean; bangumi_sync_enabled: boolean }>('/auth/config'),
  captcha: () => request<CaptchaChallenge>('/auth/captcha', { method: 'POST' }),
  login: (credentials: Credentials) =>
    request<AuthResult>('/auth/login', {
      method: 'POST',
      body: JSON.stringify(credentials),
    }),
  register: (credentials: RegisterCredentials) =>
    request<AuthResult>('/auth/register', {
      method: 'POST',
      body: JSON.stringify(credentials),
    }),
  me: (signal?: AbortSignal) => request<AccountUser>('/auth/me', { signal, cache: 'no-store' }),
  exportCollections: () => request<CollectionExport>('/auth/export'),
  deleteAccount: (password: string) => request<void>('/auth/me', {
    method: 'DELETE',
    body: JSON.stringify({ password }),
  }),
  logout: () => request<void>('/auth/logout', { method: 'POST' }),
};
