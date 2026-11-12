"use client";

import { Header } from './Header';
import { Bot } from 'lucide-react';

export default function ChatHeader() {
  return (
    <Header
      leftArea={
        <div className="flex items-center gap-3">
          <Bot size={20} className="assistant-header__icon" aria-hidden="true" />
          <span className="assistant-header__title text-xl font-bold font-sans tracking-tight">
            AI 动漫助手
          </span>
        </div>
      }
    />
  );
}
