"use client";

import { useCallback, useEffect, useRef, useState } from 'react';
import Image from 'next/image';
import { v4 as uuidv4 } from 'uuid';
import { MessageSquare, Copy, Loader2 } from 'lucide-react';
import { ChatItem } from '@lobehub/ui/chat';
import { ActionIconGroup } from '@lobehub/ui';
import type { SearchResultItem } from './SearchBar';
import ChatInput from './ChatInput';
import AssistantSidebar from './AssistantSidebar';
import ReplySubjects from './ReplySubjects';
import CoverImage from '@/components/media/CoverImage';
import type { Message, Session } from '../../stores/useChatStore';
import { useRoleStore } from '@/store/useRoleStore';
import presetRoles from '@/store/presetRoles';
import { chatSessions, chatWithBackend } from '@/lib/fetcher';
import { accountService, AUTH_CHANGED_EVENT, AUTH_SIGNAL_KEY } from '@/services/account';
import { profileService, USER_AVATAR_UPDATED_EVENT } from '@/services/profile';

const STARTER_PROMPTS = [
  '推荐三部节奏紧凑的悬疑动画',
  '帮我比较两部作品的叙事风格',
  '根据我的收藏找一部周末能看完的动画',
];

export default function ChatPage() {
  const [identity, setIdentity] = useState<{ userId: number; controller: AbortController } | null>(null);
  const [checking, setChecking] = useState(true);

  useEffect(() => {
    let current: { userId: number; controller: AbortController } | null = null;
    let verification: AbortController | undefined;
    try { localStorage.removeItem('chat-storage'); } catch { /* Storage may be disabled. */ }

    const clear = () => {
      current?.controller.abort();
      current = null;
      setIdentity(null);
    };
    const verify = async (reset: boolean) => {
      verification?.abort();
      const controller = new AbortController();
      verification = controller;
      if (reset) {
        clear();
        setChecking(true);
      }
      try {
        const user = await accountService.me(controller.signal);
        if (controller.signal.aborted || current?.userId === user.id) return;
        clear();
        current = { userId: user.id, controller: new AbortController() };
        setIdentity(current);
      } catch {
        if (!controller.signal.aborted) clear();
      } finally {
        if (!controller.signal.aborted) setChecking(false);
      }
    };
    const authChanged = () => { void verify(true); };
    const storageChanged = (event: StorageEvent) => {
      if (event.key === AUTH_SIGNAL_KEY || event.key === null) authChanged();
    };
    const focus = () => { void verify(false); };
    window.addEventListener(AUTH_CHANGED_EVENT, authChanged);
    window.addEventListener('storage', storageChanged);
    window.addEventListener('focus', focus);
    void verify(true);
    return () => {
      verification?.abort();
      current?.controller.abort();
      window.removeEventListener(AUTH_CHANGED_EVENT, authChanged);
      window.removeEventListener('storage', storageChanged);
      window.removeEventListener('focus', focus);
    };
  }, []);

  if (!identity) {
    return <div className="assistant-empty" role="status">{checking ? '正在核验登录状态…' : '登录后可以使用助手和查看会话。'}</div>;
  }
  return <UserChatPage key={identity.userId} userId={identity.userId} accountSignal={identity.controller.signal} />;
}

function UserChatPage({ userId, accountSignal }: { userId: number; accountSignal: AbortSignal }) {
  const [loading, setLoading] = useState(false);
  const [userAvatar, setUserAvatar] = useState<string | null>(null);
  // 角色选择相关状态
  const [selectedRole, setSelectedRole] = useState('preset-1'); // 默认选择第一个预设角色
  const [selectedModel, setSelectedModel] = useState('gpt-4o');
  const [selectedProvider, setSelectedProvider] = useState('openai');
  const [serverModel, setServerModel] = useState<{
    configured: boolean;
    model: string;
    provider: string;
  } | null>(null);

  const messagesEndRef = useRef<HTMLDivElement>(null);
  const [listReady, setListReady] = useState(false);
  const [sessions, setSessions] = useState<Session[]>([]);
  const [activeSessionId, setActiveSessionId] = useState<string | null>(null);
  const [currentMessages, setMessages] = useState<Message[]>([]);
  const [historyReady, setHistoryReady] = useState(false);
  const [sessionError, setSessionError] = useState('');
  const [sessionBusy, setSessionBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const busy = useRef(false);
  const stream = useRef<AbortController | null>(null);

  useEffect(() => () => stream.current?.abort(), []);

  useEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([accountSignal, controller.signal]);
    void chatSessions.list(userId, signal).then(({ threads }) => {
      if (signal.aborted) return;
      setSessions(threads);
      setListReady(true);
      setActiveSessionId((id) => id ?? threads[0]?.id ?? null);
    }).catch((error: Error) => {
      if (!signal.aborted) setSessionError(error.message);
    });
    return () => controller.abort();
  }, [userId, accountSignal, reload]);

  useEffect(() => {
    if (!activeSessionId) return;
    const controller = new AbortController();
    const signal = AbortSignal.any([accountSignal, controller.signal]);
    void chatSessions.history(userId, activeSessionId, signal).then(({ messages }) => {
      if (signal.aborted) return;
      setMessages(messages);
      setHistoryReady(true);
    }).catch((error: Error) => {
      if (!signal.aborted) setSessionError(error.message);
    });
    return () => controller.abort();
  }, [userId, accountSignal, activeSessionId, reload]);

  const selectSession = (id: string | null) => {
    if (id === activeSessionId || accountSignal.aborted) return;
    setMessages([]);
    setHistoryReady(false);
    setSessionError('');
    setActiveSessionId(id);
  };

  const runSessionAction = async (action: () => Promise<void>) => {
    if (busy.current || accountSignal.aborted) return;
    busy.current = true;
    setSessionBusy(true);
    setSessionError('');
    try {
      await action();
    } catch (error) {
      if (!accountSignal.aborted) setSessionError(error instanceof Error ? error.message : '会话操作失败');
    } finally {
      busy.current = false;
      if (!accountSignal.aborted) setSessionBusy(false);
    }
  };

  useEffect(() => {
    let active = true;
    void fetch('/api/v1/assistant/config')
      .then(async (response) => {
        if (!response.ok) return null;
        return response.json() as Promise<{
          configured: boolean;
          model: string;
          provider: string;
        }>;
      })
      .then((config) => {
        if (!active || !config) return;
        setServerModel(config);
        if (config.configured) {
          setSelectedModel(config.model);
          setSelectedProvider(config.provider);
        }
      })
      .catch(() => {
        if (active) setServerModel(null);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    let active = true;
    const handleAvatarUpdate = (event: Event) => {
      setUserAvatar((event as CustomEvent<string | null>).detail);
    };
    window.addEventListener(USER_AVATAR_UPDATED_EVENT, handleAvatarUpdate);
    void profileService.getProfile()
      .then((profile) => {
        if (active) setUserAvatar(profile.avatar_url);
      })
      .catch(() => {
        if (active) setUserAvatar(null);
      });
    return () => {
      active = false;
      window.removeEventListener(USER_AVATAR_UPDATED_EVENT, handleAvatarUpdate);
    };
  }, []);

  // 从 Store 获取所有自定义角色
  const customRoles = useRoleStore((s) => s.customRoles);

  // 处理角色选择变化
  const handleRoleChange = (roleId: string) => {
    setSelectedRole(roleId);
  };

  const handleModelChange = useCallback((modelId: string, provider: string) => {
    setSelectedModel(modelId);
    setSelectedProvider(provider);
  }, []);

  const handleCreateSession = () => runSessionAction(async () => {
    const thread = await chatSessions.create(userId, accountSignal);
    if (accountSignal.aborted) return;
    setSessions((current) => [thread, ...current]);
    selectSession(thread.id);
  });

  const handleDeleteSession = (sessionId: string) => {
    if (!window.confirm('删除这个会话及其所有消息？')) return;
    void runSessionAction(async () => {
      await chatSessions.remove(userId, sessionId, accountSignal);
      if (accountSignal.aborted) return;
      setSessions((current) => current.filter((session) => session.id !== sessionId));
      if (sessionId === activeSessionId) selectSession(sessions.find((session) => session.id !== sessionId)?.id ?? null);
    });
  };

  const handleRenameSession = (session: Session) => {
    const title = window.prompt('会话名称', session.title)?.trim();
    if (!title || title === session.title) return;
    void runSessionAction(async () => {
      const updated = await chatSessions.rename(userId, session.id, title, accountSignal);
      if (!accountSignal.aborted) setSessions((current) => current.map((item) => item.id === session.id ? updated : item));
    });
  };

  const handleDeleteTurn = (turnId: string) => {
    if (!activeSessionId || !window.confirm('删除这轮提问、回复和引用？')) return;
    void runSessionAction(async () => {
      await chatSessions.removeTurn(userId, activeSessionId, turnId, accountSignal);
      if (accountSignal.aborted) return;
      setMessages((messages) => messages.filter((message) => message.turnId !== turnId));
      const { threads } = await chatSessions.list(userId, accountSignal);
      if (!accountSignal.aborted) setSessions(threads);
    });
  };

  // 获取当前选中角色的详细信息
  const getSelectedRole = () => {
    // 合并预设角色和自定义角色
    const allRoles = [...presetRoles, ...customRoles];
    // 查找选中的角色
    return allRoles.find(role => role.id === selectedRole);
  };

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [currentMessages, loading]);

  const handleSend = async (text: string, contextItems: SearchResultItem[]) => {
    if ((!text.trim() && !contextItems.length) || busy.current || accountSignal.aborted) return;
    if (!activeSessionId || !historyReady) return;
    busy.current = true;
    const controller = new AbortController();
    stream.current = controller;
    const signal = AbortSignal.any([accountSignal, controller.signal]);
    const userMessage: Message = {
      id: uuidv4(), role: 'user', content: text || '看看这些作品',
      createdAt: new Date(), extra: { contextItems },
    };
    const reply: Message = { id: uuidv4(), role: 'assistant', content: '', createdAt: new Date() };
    setMessages((messages) => [...messages, userMessage, reply]);
    setLoading(true);
    setSessionError('');
    const updateReply = (update: (message: Message) => Message) => {
      if (!signal.aborted) setMessages((messages) => messages.map((message) => message.id === reply.id ? update(message) : message));
    };
    const selectedRoleConfig = getSelectedRole();
    try {
      await chatWithBackend({
        messages: [{ role: 'user', content: userMessage.content }],
        reference_subject_ids: contextItems.map((item) => item.subjectId),
        provider: selectedProvider,
        model: selectedModel,
        temperature: selectedRoleConfig?.temperature ?? 0.7,
        prompt_config: selectedRoleConfig?.promptConfig,
        thread_id: activeSessionId,
        userId,
        signal,
        onMessageChunk: (chunk) => updateReply((message) => ({ ...message, content: message.content + chunk })),
        onProgress: (progress) => updateReply((message) => ({ ...message, progress })),
        onComplete: (turnId, subjects) => {
          if (signal.aborted) return;
          setMessages((messages) => messages.map((message) => {
            if (message.id === reply.id) return { ...message, turnId, subjects, progress: undefined };
            if (message.id === userMessage.id) return { ...message, turnId };
            return message;
          }));
        },
      });
      const { threads } = await chatSessions.list(userId, signal);
      if (!signal.aborted) setSessions(threads);
    } catch (error) {
      if (!signal.aborted) {
        setMessages((messages) => messages.filter((message) =>
          message.id !== reply.id || message.content));
        setSessionError(error instanceof Error ? error.message : '助手暂时无法回答');
      }
    } finally {
      busy.current = false;
      if (!signal.aborted) setLoading(false);
    }
  };

  return (
    <div className="assistant-layout">
      <AssistantSidebar
        sessions={sessions}
        activeSessionId={activeSessionId}
        disabled={!listReady || sessionBusy || loading}
        onCreate={handleCreateSession}
        onRename={handleRenameSession}
        onDelete={handleDeleteSession}
        onSelect={selectSession}
      />

      <section className="assistant-conversation" aria-label="与 AniNexus 助手对话">
        {sessionError && <div role="alert" className="assistant-data-note">
          {sessionError}{' '}
          {!historyReady && <button type="button" onClick={() => { setSessionError(''); setReload((value) => value + 1); }}>重试</button>}
        </div>}
        <div className="assistant-messages">
          <div className="assistant-message-list">
            {activeSessionId && !historyReady && !sessionError && <p role="status">正在加载会话…</p>}
            {listReady && (!activeSessionId || historyReady) && currentMessages.length === 0 && (
              <div className="assistant-empty">
                <div className="assistant-empty__icon"><MessageSquare size={27} /></div>
                <h2>想从哪部作品聊起？</h2>
                <p>可以直接提问，也可以先引用作品，让推荐和比较更贴近你的兴趣。</p>
                <div className="assistant-empty__prompts">
                  {!activeSessionId && <button type="button" disabled={sessionBusy} onClick={handleCreateSession}>新建会话</button>}
                  {activeSessionId && STARTER_PROMPTS.map((prompt) => (
                    <button type="button" key={prompt} disabled={loading || sessionBusy} onClick={() => handleSend(prompt, [])}>
                      {prompt}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {currentMessages.map((msg: Message) => {
                const handleCopy = () => void navigator.clipboard.writeText(msg.content);
                const items = [
                  {
                    key: 'copy',
                    icon: Copy,
                    label: '复制',
                  },
                ];
                
                return (
                  <ChatItem
                    key={msg.id}
                    placement={msg.role === 'user' ? 'right' : 'left'}
                    message={msg.content || ' '}
                    markdownProps={{ enableImageGallery: false }}
                    renderMessage={(defaultMessageNode) => (
                      <div className="flex flex-col gap-2">
                        {msg.role === 'user' && msg.turnId && (
                          <button type="button" className="assistant-turn-delete" disabled={sessionBusy || loading}
                            onClick={() => msg.turnId && handleDeleteTurn(msg.turnId)}>删除本轮</button>
                        )}
                        {msg.content && (
                          <div className="w-full">
                            {defaultMessageNode}
                          </div>
                        )}
                        {msg.subjects && msg.subjects.length > 0 && <ReplySubjects subjects={msg.subjects} />}
                        {!msg.content && loading && msg.id === currentMessages[currentMessages.length - 1]?.id && (
                          <div className="assistant-answer-loading" role="status">
                            <Loader2 size={15} aria-hidden="true" />
                            {msg.progress || '正在整理回答'}
                          </div>
                        )}
                      </div>
                    )}
                    time={new Date(msg.createdAt).getTime()}
                    avatar={{
                      title: msg.role === 'user' ? '用户' : 'AniNexus',
                      avatar: (
                        <Image
                          alt={msg.role === 'user' ? '用户' : 'AniNexus'}
                          className="assistant-message-avatar"
                          src={msg.role === 'user' && userAvatar ? userAvatar : '/Icon.png'}
                          width={40}
                          height={40}
                          unoptimized
                        />
                      ),
                    }}
                    messageExtra={
                      msg.role === 'user' && msg.extra?.contextItems && msg.extra.contextItems.length > 0 && (
                        <div className="assistant-reference-list">
                          {msg.extra.contextItems.map((ref) => (
                            <div className="assistant-reference" key={ref.id} title={ref.title}>
                              <span className="assistant-reference__cover"><CoverImage src={ref.cover || '/Icon.png'} alt="" fill sizes="18px" /></span>
                              <span>{ref.title}</span>
                            </div>
                          ))}
                        </div>
                      )
                    }
                    actions={
                      <ActionIconGroup
                        items={items}
                        onActionClick={(action) => {
                          if (action.key === 'copy') {
                            handleCopy();
                          }
                        }}
                      />
                    }
                  />
                );
            })}
            <div ref={messagesEndRef} />
          </div>
        </div>

        <p className="assistant-data-note">消息、当前对话上下文、相关历史片段和推荐所需的收藏信息可能发送给当前配置的模型服务商。</p>
        {activeSessionId && historyReady && <ChatInput
          key={activeSessionId}
          onSend={handleSend}
          loading={loading || sessionBusy}
          selectedRole={selectedRole}
          onRoleChange={handleRoleChange}
          selectedModel={selectedModel}
          onModelChange={handleModelChange}
          serverModel={serverModel}
        />}
      </section>
    </div>
  );
}
