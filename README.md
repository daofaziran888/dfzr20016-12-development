# 客服意图自动分拣台

客服人员将用户咨询文本输入分拣台，系统基于本地规则匹配和文本相似度计算自动预测意图分类，低置信度转人工复核，复核结果回流参与下一次匹配优化。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 咨询登记 | `inquiry` | 咨询记录 | 用户编号、咨询内容、咨询渠道 |
| 意图预测 | `intent_predict` | 预测结果 | 原始咨询、预测分类、置信度分数 |
| 人工复核 | `human_review` | 复核记录 | 原预测分类、人工判定、修正原因 |
| 意图分类 | `category` | 意图类别 | 类别名称、关键词集、优先级 |
| 关键词库 | `keyword_lib` | 关键词 | 关键词、所属类别、匹配权重 |
| 相似案例 | `similar_case` | 历史案例 | 参考咨询、参考分类、相似度分值 |
| 用户反馈 | `feedback` | 反馈记录 | 关联咨询、反馈类型、反馈日期 |
| 转接路由 | `routing` | 路由规则 | 意图类别、目标坐席、转接条件 |
| 模型统计 | `model_stats` | 统计指标 | 统计日期、总预测量、准确率 |
| 批量导入 | `batch_load` | 导入批次 | 数据来源、导入数量、导入日期 |
| 坐席管理 | `agent` | 坐席信息 | 坐席姓名、技能组、在线状态 |
| 升级报送 | `escalation` | 升级记录 | 咨询编号、升级原因、当前处理 |
| 应答模板 | `template_reply` | 话术模板 | 模板名称、适用类别、话术内容 |
| 响应时效 | `sla` | 时效记录 | 咨询编号、首次响应、解决时长 |
| 质检抽样 | `quality` | 质检记录 | 被检咨询、质检标准、抽检评分 |
| 知识条目 | `knowledge` | 知识库 | 条目标题、所属分类、内容摘要 |
| 标注工具 | `label_tool` | 标注数据 | 原始文本、标注类别、标注人员 |
| 阈值配置 | `threshold` | 配置参数 | 参数名称、当前阈值、生效时间 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 工作台使用

分类器在本机用带标签的反馈样本构建 TF-IDF 向量，按余弦相似度寻找邻近样本。样本不足或类别分数接近时转人工复核，复核记录会进入后续预测。无需模型密钥。

## 待复核咨询视图

低置信度预测会自动开立「低置信接续」复核单，集中在左侧导航的 **待复核咨询**（`/review-queue`）办理，与通用人工复核模块分开：

- 列表分 **仍待领取**（待领取/处理中/已交接）和 **已办结** 两栏，按「首选主题 → 入队时间 → 复核单 id」全序排序、服务端分页，同分钟记录翻页不遗漏、不重复。
- 同一咨询编号（如 `INQU-0007`）每次低置信接续按轮次递增；相同文本在不同咨询编号下各自独立排队、独立办理。
- 队列状态机：`待领取 → 处理中 → 已办结`，支持每轮一次「退回队列」和「交班」（处理中 → 已交接 → 他人领取续办）。
- 接续单必须先「领取」才能保存草稿或提交；非领取人打开会看到单据在谁手里、自己能否提交。已经有人工结论的同一轮单据拒绝任何改判。
- 新接续单会挂接上一轮已受理判定并预填，可沿用原判定或作为新一轮判定提交。
- 提交即生成「已确认」训练样本（文本为咨询原文），复核单回写样本编号形成 `咨询编号 → 复核单 → 训练样本` 溯源链；预测结果的 `采用样本` 与 `GET /api/review-queue/trace/{inquiry_id}` 可追溯最终生效判定。

队列专用接口（业务校验都在 `HumanReviewService`，路由层不做判断）：

```text
GET  /api/review-queue?view=pending|done&topic=&inquiry=&page=&size=
GET  /api/review-queue/{entry_id}?agent=          # 详情含 可提交/占用提示/办理位置
POST /api/review-queue/{entry_id}/claim           # 领取
POST /api/review-queue/{entry_id}/draft           # 保存草稿（不进训练样本）
POST /api/review-queue/{entry_id}/submit          # 提交复核，办结并生成训练样本
POST /api/review-queue/{entry_id}/return          # 退回待领取（每轮一次）
POST /api/review-queue/{entry_id}/handover        # 交班
GET  /api/review-queue/trace/{inquiry_id}         # 最终生效判定与训练样本追溯
```

队列接续单不能通过通用 `/api/human_review/{id}/actions` 办理，以免绕过领取/冲突守卫。
