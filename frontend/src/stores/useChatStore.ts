export interface ReplySubject {
  id: number;
  title: string;
  cover: string | null;
}

export interface ContextItem {
  cover?: string;
  id: string;
  title: string;
}

export interface MessageExtra {
  contextItems?: ContextItem[];
}

// 定义消息类型
export interface Message {
  turnId?: string;
  id: string;
  role: 'user' | 'assistant' | 'system';
  content: string;
  createdAt: Date;
  extra?: MessageExtra;
  subjects?: ReplySubject[];
  progress?: string;
}

// 定义会话元数据类型
export interface Session {
  id: string;
  title: string;
  updatedAt: Date;
}
