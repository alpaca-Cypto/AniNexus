# Store / Stores 模块

基于 Zustand 的前端状态管理。

> **注意**: 存在 `store/` 和 `stores/` 两个目录，属于历史遗留。`store/` 存放应用级配置与角色管理，`stores/` 仅含聊天状态。

## store/ — 应用级 Store

| 文件 | Store 名 | 持久化 | 职责 |
|------|----------|--------|------|
| [useApiStore.ts](useApiStore.ts) | `useApiStore` | ✅ localStorage | 15+ LLM 服务商 API Key 配置（OpenAI/Azure/DeepSeek/Kimi 等） |
| [useRoleStore.ts](useRoleStore.ts) | `useRoleStore` | ✅ localStorage | 自定义 AI 角色 CRUD + 导出/导入 |
| [models.ts](models.ts) | — | — | 类型定义（Role, Model, PromptConfig）+ MODEL_LIST 常量 |
| [presetRoles.ts](presetRoles.ts) | — | — | 3 个预设角色（漫评分析师/吐槽役/傲娇猫娘） |
| [useHasHydrated.ts](useHasHydrated.ts) | — | — | SSR 水合完成检测 Hook |

## stores/ — 聊天 Store

| 文件 | Store 名 | 持久化 | 职责 |
|------|----------|--------|------|
| [useChatStore.ts](../stores/useChatStore.ts) | 会话与消息类型 | 服务端 | 会话、消息和工具调用类型 |

## 架构问题

1. **聊天状态**：助手页面在内存保留当前账号的会话数据，服务端负责持久化。
2. **目录分裂**: `store/` vs `stores/` 两个目录无明确划分标准，建议合并
3. **模型配置**：API Key 通过 `getState()` 在 fetcher 中读取。
