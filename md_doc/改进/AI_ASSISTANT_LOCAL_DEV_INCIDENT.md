# AI 助手本地开发验收踩坑记录

## 发生了什么

2026 年 12 月 1 日，AI 助手增加了中文查询进度、最终正文检查和作品卡片。为验证界面，临时在 `127.0.0.1:3100` 启动了独立预览，使用模拟模型和内存数据库。模拟模型总是返回同一组推荐，最初的示例封面也误用了站内横幅。预览地址被当作新版助手交给用户，导致用户换问题仍得到相同回复。

用户平时打开的是 `http://localhost:3000/assistant`。当时这个地址由此前构建的 Docker 前端提供，实际加载的 JavaScript 仍含旧工具调用面板。工作区代码里的改动已经存在，运行中的容器仍使用原镜像。临时预览的会话也保存在独立数据库里。

## 如何辨别问题出在哪一层

| 现象 | 先核对 |
| --- | --- |
| 重复得到同一组推荐 | 确认页面的 API 代理目标、模型配置和测试替身是否仍在运行 |
| 源码已改，页面仍显示工具函数名 | 查监听端口的进程或容器，确认页面加载的是工作区生成的资源 |
| 封面与标题对应不上 | 用该卡片的作品详情链接核对目录记录及图片来源，按同一作品 ID 比对 |
| Archive 封面一片空白 | 用相同作品的图片地址检查 `/api/cover`。若 Bangumi CDN 直连超时，而本机已有代理可用，为 Next.js 进程设置 `NODE_USE_ENV_PROXY=1` 和该代理的 `HTTPS_PROXY`，将本机 API 地址留在 `NO_PROXY` |
| 换了地址之后没有登录或模型配置 | 检查原先使用的主机名。登录 Cookie 按主机保存，本地模型设置还受端口影响 |
| 同一账号的聊天历史不同 | 确认前后端代理落到同一个数据库，检查账号和会话归属 |
| 健康检查成功，但作品搜索报数据库字段缺失 | 健康检查只证明能连库。对照真实表结构和 Alembic 版本，再跑作品搜索确认迁移到位 |
| 模型显示已配置，发送消息仍失败 | 确认后端能连接模型服务，再检查提供方是否接受凭据。配置存在、网络可达、认证成功是三个独立状态 |

## 本机开发方式

本地验证使用工作区的 Next.js 和 FastAPI，统一访问 `http://localhost:3000/assistant`。本机后来换用的 Bangumi Archive 目录存在 `aninexus-production-mysql-1` 挂载的 `aninexus-production_mysql_data` 卷内。旧的 `backend/.env` 指向 `127.0.0.1:3306` 上的独立容器 `mysql`，这份配置已经不能代表当前使用的数据。启动本机后端前，要核对实际目标的数据卷和目录来源。模型凭据可以由本机已有的私有密钥文件或用户本地配置提供，排查时只确认是否已配置。

1. 先确认占用 `3000` 的实例与目标 MySQL 容器。按下文的本机覆盖配置启动 Archive MySQL。本机 FastAPI 从 `127.0.0.1:13306` 直连该库，继续使用 Archive 库的私有凭据文件，并设置 `AUTO_CREATE_TABLES=false`。后端健康检查 `http://127.0.0.1:8000/api/v1/health` 应返回数据库可连接，再检查作品目录的来源和数量，确认连对库。
2. 从 `frontend` 启动 Next.js 开发服务，监听 `127.0.0.1:3000`。将 `API_PROXY_URL` 指向 `http://127.0.0.1:8000`。若端口已被占用，先辨认监听者和使用场景。
3. 在 Chrome 打开 `localhost:3000/assistant`。核对页面显示的是真正的新版助手。如需检查运行版本，可以读取页面的脚本资源，搜索新卡片的样式名 `assistant-reply-subjects` 以及旧面板的 `assistant-tool-call`。
4. 用实际模型和开发账号验收。若仅为查看界面使用模拟响应，清楚标注预览用途，在完成界面检查后关闭临时服务。

这次切换时，我先沿用旧的 `backend/.env`，启动并迁移了旧开发库，导致页面显示另一套数据。核对后确认 Archive 库已有 665,633 条 Bangumi 作品，迁移已在 `16e81ce71eac`，可直接供本机后端使用。检查数据库身份应放在启动和迁移之前，单靠健康检查无法区分两套库。

### 区分两种启动方式

| 用途 | 前端与后端 | 数据库 |
| --- | --- | --- |
| 本机改代码和验收 | Next.js 源码监听 `127.0.0.1:3000`，FastAPI 源码监听 `127.0.0.1:8000` | 现有 Archive MySQL，Windows 后端通过 `127.0.0.1:13306` 访问 |
| Docker 部署预览 | `start.cmd` 或 `start-docker.cmd` 启动 Compose 服务，使用 `aninexus-production-frontend` 和 `aninexus-production-backend` 镜像 | 同一 Compose 项目的 Archive MySQL |

Docker 镜像保存在 Docker Desktop 的 Linux 镜像存储中，本机引擎报告的数据根目录为 `/var/lib/docker`。Archive 数据单独存在 `aninexus-production_mysql_data` 卷里。本机旧前后端镜像和对应容器已删除。机器上原有的 `scripts/start.ps1` 和 `backend/.env` 仍是旧开发库的启动入口，用它们前要确认目标库。

以前用 `aninexus-local-archive-db-bridge` 提供回环端口。现在使用 [本机专用 Compose 覆盖](../../compose.local-archive.yaml)，把 MySQL 的 `3306` 直接映射到 Windows 的 `127.0.0.1:13306`，并把原数据卷声明为外部卷。此配置要求原 Archive 数据卷事先存在。下次从仓库根目录启动数据库时，明确指定 `mysql` 服务。

```powershell
docker compose --env-file .env.production.local -f compose.production.yaml -f compose.production.local-secrets.yaml -f compose.local-archive.yaml up -d --no-deps --no-build --pull never --wait mysql
```

接着启动本机 FastAPI 与 Next.js。FastAPI 启动前应覆盖旧 `backend/.env` 的数据库连接，目标主机为 `127.0.0.1`、端口为 `13306`，用户名和数据库名均为 `aninexus`。凭据文件沿用 `.env.production.local` 指定的 `ANINEXUS_MYSQL_PASSWORD_FILE`。服务器部署继续使用服务器自己的 Compose 配置。

下次启动后可用下面两项辨别运行环境。容器列表应显示 Archive MySQL 在运行。使用本机源码模式时，前后端 Compose 容器应处于停止状态或不存在。

```powershell
docker ps -a --filter name=aninexus-production
Invoke-RestMethod 'http://localhost:3000/api/v1/subjects?limit=1' |
  Select-Object total, @{Name='source'; Expression={$_.items[0].subject.source}}
```

确认作品来源为 `bangumi`，数量符合 Archive 库当前规模。数量会随 Archive 同步更新。

## 助手改动验收清单

- [ ] 在同一地址分别问作品详情、收藏推荐和无关问题。详情与推荐随问题变化，无关问题走范围提示。
- [ ] 查询期间只展示中文进度。最终正文生成后再展示，复制正文和打开历史时也检查工具名、内部字段及显式 ID。
- [ ] 工具返回作品时，有封面的作品优先显示，且封面、标题、详情页来源一致。封面等比铺满，并可点击打开对应详情。
- [ ] 无封面的条目用文字链接展示，重复作品只出现一次，纯统计回复没有作品卡片。
- [ ] 刷新或重开历史会话后，正文、封面和链接仍可用。打开作品搜索弹窗，检查 Next.js 开发面板是否出现头像或触发按钮的警告。

## 服务器发布前

整理出包含前后端与必要迁移的可审查提交，再用该提交构建和验证发布镜像。助手流事件和历史响应格式由前后端共同使用，应在同一版镜像中验证。若本次包含数据库迁移，先在备份上演练，再验证旧会话和新版卡片读取。上线后从实际服务器地址复查运行版本和核心问答路径。
