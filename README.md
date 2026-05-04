# OpenClaw 飞书会议助手

面向飞书 AI 校园大赛的 OpenClaw Skill 项目。项目目标是把一次会议从“临时沟通”变成“可准备、可总结、可沉淀、可复用”的项目协作闭环。

会议助手围绕飞书日历、项目群、iWiki 知识库、智能纪要和 Base 台账工作。用户只需要自然表达开会需求，助手会完成项目信息确认、会议预约、差异化会前卡、会后总结和项目记忆沉淀。

## 核心能力

- **真实会议预约**：创建飞书日程时校验视频会议入口，避免只生成日历事件却没有会议资源。
- **项目 route 管理**：每个会议归属到一个项目空间，项目群、知识库、资料和台账按 route 隔离。
- **新项目自动准备空间**：新项目直接创建项目群和 iWiki 知识库，并把参会人加入协作空间。
- **复用项目谨慎拉人**：复用已有项目群时，仅在存在群外参会人时询问是否拉入。
- **会前资料收集**：支持飞书链接和本地资料，统一进入本次会议的知识库工作区。
- **差异化会前卡**：项目群收到公共背景卡，参会人收到结合资料、历史行动项和职责线索生成的个人卡。
- **临时会议补发会前卡**：会议创建时如果已经进入会前提醒窗口，会立即补发会前卡。
- **会后智能纪要等待**：会议结束后自动等待飞书智能纪要生成，未就绪时自动重试。
- **会后总结与台账沉淀**：自动生成决策、风险、待确认行动项和会后总结，并写入项目知识库和 Base 台账。

## Demo 工作流

```text
用户提出开会需求
  ↓
补齐主题、目标、时间、参会人
  ↓
判断新项目或复用已有项目
  ↓
准备项目群与 iWiki 知识库
  ↓
收集或确认没有会前资料
  ↓
创建飞书日程和视频会议
  ↓
生成会议知识库工作区
  ↓
分发公共会前卡和个人会前卡
  ↓
会议结束后等待智能纪要
  ↓
生成会后总结、行动项和项目记忆
  ↓
同步项目群并沉淀到知识库
```

面向视频展示的旁白稿在：

[skills/lark-meeting-copilot/DEMO_WORKFLOW_SCRIPT.md](skills/lark-meeting-copilot/DEMO_WORKFLOW_SCRIPT.md)

## 项目结构

```text
.
├── README.md
├── examples/
│   └── meeting_copilot.sample.json
├── skills/
│   └── lark-meeting-copilot/
│       ├── SKILL.md
│       ├── DEMO_WORKFLOW_SCRIPT.md
│       └── scripts/
│           ├── bootstrap.py
│           ├── route_manager.py
│           ├── meeting_orchestrator.py
│           ├── materials_ingest.py
│           ├── workspace_manager.py
│           ├── sync_meeting_jobs.py
│           ├── send_prebrief_job.py
│           ├── post_meeting_job.py
│           ├── process_minutes.py
│           ├── ledger_manager.py
│           ├── validate_config.py
│           ├── build_prebrief.py
│           ├── send_prebrief.py
│           ├── common.py
│           └── config_schema.json
└── tests/
    ├── test_config_routes.py
    └── test_meeting_flow.py
```

## 快速开始

### 1. 安装 Skill

将 Skill 复制到 OpenClaw workspace：

```bash
mkdir -p ~/.openclaw/workspace/skills
cp -R skills/lark-meeting-copilot ~/.openclaw/workspace/skills/
```

### 2. 初始化配置

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/bootstrap.py
```

运行后会生成本机运行配置：

```text
~/.openclaw/config/lark-meeting-copilot/meeting_copilot.json
~/.openclaw/state/lark-meeting-copilot/state.json
```

这些文件包含租户、群聊、知识库、Base 等运行时资源，不应提交到仓库。

### 3. 配置项目 route

新项目可以直接创建项目群、知识库和台账：

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/route_manager.py upsert \
  --route-id project-alpha \
  --name "Project Alpha" \
  --create-chat "Project Alpha 项目群" \
  --chat-user-id ou_xxx \
  --wiki-space-name "Project Alpha 知识库" \
  --ensure-iwiki \
  --ensure-ledger
```

如果用户只提供姓名或邮箱，先做用户解析，再选择正确的飞书用户：

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/route_manager.py resolve-users \
  --query "<姓名或邮箱>"
```

### 4. 校验配置

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/validate_config.py
```

如果当前没有任何 route，校验会返回 `ok: false`，表示还没有可用业务项目空间，并不代表程序损坏。

## 会议创建示例

OpenClaw 正常使用时会根据用户自然语言自动推进。下面命令用于本地调试和复现。

先生成会议草稿：

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/meeting_orchestrator.py draft \
  --title "Project Alpha 方案评审" \
  --goal "确认方案范围、风险和下一步行动" \
  --start "2026-05-08T15:00:00+08:00" \
  --end "2026-05-08T16:00:00+08:00" \
  --route-id project-alpha \
  --attendee-id ou_xxx
```

如果有会前资料：

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/materials_ingest.py \
  --route-id project-alpha \
  --meeting-key <meeting-key> \
  --text "资料：https://tenant.feishu.cn/wiki/..."

python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/materials_ingest.py \
  --route-id project-alpha \
  --meeting-key <meeting-key> \
  --complete
```

创建正式会议：

```bash
python3 ~/.openclaw/workspace/skills/lark-meeting-copilot/scripts/meeting_orchestrator.py create \
  --route-id project-alpha \
  --title "Project Alpha 方案评审" \
  --goal "确认方案范围、风险和下一步行动" \
  --start "2026-05-08T15:00:00+08:00" \
  --end "2026-05-08T16:00:00+08:00" \
  --attendee-id ou_xxx \
  --materials-confirmed
```

如果没有会前资料，将 `--materials-confirmed` 换成 `--no-materials`。

## 会前与会后自动流程

会前流程：

- 正常会议在开始前 `route.prebrief_offset_minutes` 自动分发会前卡。
- 临时会议进入提醒窗口后，会立即补发会前卡。
- 会前卡会先刷新飞书日历中的真实参会人，再生成公共卡和个人卡。

会后流程：

- 会议结束后自动检查飞书智能纪要是否可用。
- 纪要未就绪时进入等待和重试状态。
- 超出等待窗口后才提示用户补充纪要链接或文件。
- 拿到纪要后自动生成会后总结、决策、风险和待确认行动项。
- 会后内容归档到 route iWiki，并同步到项目群和 Base 台账。

## 测试

运行单元测试：

```bash
python3 -m unittest discover -s tests
```

当前测试覆盖：

- route 匹配、弱匹配和歧义处理
- route-scoped 知识检索
- 新项目建群和 iWiki 成员加入
- 临时会议会前卡补发
- 明确会议时长校验
- 日历参会人刷新
- 差异化个人会前卡
- 会后智能纪要 token 发现
- 会后等待与重试状态
- 模拟纪要测试门禁

## 安全与可迁移性

- 仓库不保存真实 `open_id`、`chat_id`、知识库 token、Base token 或飞书文档 token。
- 租户资源只保存在本机 OpenClaw 配置中。
- `fallback.control_chat_id` 只接收控制通知和异常提示，不用于业务会前卡分发。
- route 未确认时，不进行全局知识搜索，也不发送业务资料。
- 创建真实飞书任务前必须经过用户确认，会后总结流程默认只生成待确认行动项。

## 当前状态

项目已从早期固定场景 Demo 重构为 route 驱动的 OpenClaw Skill。当前重点能力是会议全链路闭环：创建会议、准备项目空间、分发会前卡、等待智能纪要、生成会后总结、更新知识库和台账。
