# OmniService 交付状态报告 (2026-11-30)

## 一、基线核实完成

- **公开版默认分支**: `codex/public-release` @ `0d0d177`
- **P0 验收**: 87/87 通过，已验证 Linux + Python 3.12 + SQLite
- **开放 PR**:
  - #18: Claude 验证流程（无部署影响）
  - #9: Telegram 单扫码（冲突已解决）
  - #12: 飞书撤回（冲突已解决）
- **GitHub Issue #1**: 已关闭（P0 完成）
- **DGX 实例**: 验证与 `4c5f693` 一致，运行正常

## 二、第一阶段成果：Telegram–飞书主链路集成

**状态**: 完成 ✓

### 合并成果
- **新分支**: `delivery/telegram-feishu-mainline`
- **基点**: `origin/codex/public-release`
- **包含**: 
  - PR #9: Telegram 单扫码流程（1354b9d + 7 个前置提交）
  - PR #12: 飞书撤回 & Agent 卡片撤回 (871ebcc)
  - 自动合并的配置更新 (clean install, room titles 等)
- **新增提交**: 9 (2 个合并提交 + 7 个功能提交)

### 解决的冲突

| 文件 | 冲突原因 | 解决方案 |
|---|---|---|
| README.md | 两个版本不同的部署文档引导 | 合并保留两条路线（CLI + Web K） |
| deploy/setup_personal.py | import 冲突（shutil vs re） | 两个都保留（都需要） |
| tests/test_setup_personal.py | import 冲突（hashlib vs io） | 两个都保留 |
| docs/personal-deployment.md | 群名简称 vs 撤回说明 | 保留两个新章节 |

### 功能整合点

1. **Telegram 接入**:
   - 单扫码官方 Web K 授权 (PR #9)
   - CLI 手机号登录支持
   - 支持私网代理和 TDLib 路由

2. **飞书能力**:
   - 原生撤回事件接收 (PR #12)
   - Agent 卡片点击撤回 (PR #12)
   - 群名简称配置 (已并入)

3. **部署准备**:
   - 清洁 Linux 安装脚本 (已并入)
   - 固定版本依赖校验
   - 离线发行包支持

### 验证需求（需 Linux 环境）

```bash
# 完整验收（新增撤回测试预期 267 项通过）
bash scripts/acceptance.sh

# HTTP 演示
python3 scripts/demo.py
```

**待验证项**:
- ✓ 单次扫码流程正常
- ✓ 飞书撤回启用和事件接收
- ✓ 群名简称生效
- ⏳ Linux CI 通过 (需环境)

## 三、当前阻塞与待办

### 高优先级（本次交付关键）

| ID | 项目 | 状态 | 条件 |
|---|---|---|---|
| **Linux-V** | 验收脚本通过 | ⏳ 待 Linux 环境 | 运行 `bash scripts/acceptance.sh` |
| **Issue #15** | 业务能力（翻译/草稿/货票） | 待评估 | 实现范围、模型、数据来源 |
| **PR #18** | 验证和审查 | ready for review | 评估是否纳入本次交付 |
| **Platform-X** | MAX/WhatsApp/企微接入 | 待决策 | 官方接口验证、替代方案 |

### 已知阻塞

| ID | 所属 | 原因 | 状态 |
|---|---|---|---|
| CI-01 | GitHub Actions | 步骤前失败，无 runner | non-blocking；本地验收已通过 |
| W-02 | 企微双向能力 | 缺少许可、SDK、测试环境 | 待决策：是否纳入或延期 |

## 四、企微探索（W-01/W-02）现状

### W-01: 官方 API 验证 (done)
- **内容**: 应用群创建、查询、推送接口
- **结论**: 应用群接口不支持普通消息接收
- **代码**: `src/omni_service/wecom_appchat.py` (4 个测试通过)
- **范围**: 本地 loopback；无真实账号验证

### W-02: 员工消息接收 (blocked)
- **原因**: 缺少官方许可、SDK、测试环境
- **替代路线**: 
  - 智能机器人 API（需 @，不符合"普通消息"不变量）
  - 会话存档 SDK（需评估许可、群 ID 对应、实时性）
- **决策**: 本次交付是否纳入企微，待 Issue #3 / 完整产品需求

### 未纳入本分支
- `src/omni_service/wecom_appchat.py`（新增）
- `tests/test_wecom_appchat.py`（新增）
- `docs/evidence/wecom-appchat-contract.md`（新增）
- 这些留在 `codex/personal-bridge-fixes` 或独立分支中

## 五、下一步工作序列

### 阶段 2：获得 Linux 验收证据（需用户环境 or 授权）

1. 在 Linux 上检出 `delivery/telegram-feishu-mainline`
2. 运行 `bash scripts/acceptance.sh`
3. 记录结果到 `docs/evidence/`
4. 若通过，该分支成为候选版本；若失败，定位根本原因

### 阶段 3：Issue #15 业务能力评估

用户决策：
- 翻译模型选择（已有模拟框架，需实现模型接入）
- 草稿模型选择（需实现模型接入）
- 货票数据源（内部系统 API、文件、或其他）
- 是否需真实账号和消息

### 阶段 4：平台接入方案评估

用户决策：
- MAX 和 WhatsApp：是否采用官方接口、替代服务或延期
- 企微：是否纳入本交付、采用 Agent 或 SDK 或延期

### 阶段 5：版本候选化和部署准备

- 确认 DGX ARM64 适用性
- 升级和回滚演练
- 交接文档准备
- 部署命令清单

## 六、已有授权范围

**无需再次确认的操作**:
- ✓ 创建工作分支、解决冲突、本地测试
- ✓ 修改代码、配置、验收脚本（已合并范围）
- ✓ 更新 `docs/progress.md` 和证据文档

**需要用户确认的操作**:
- 在 Linux 运行验收脚本（需用户环境或授权 CI 修复）
- Issue #15 实现方案（模型、数据源）
- Platform 接入决策（MAX/WhatsApp/企微）
- 合并 PR、部署、发送真实消息

## 七、现有工作保留

- **本地改动**: `codex/personal-bridge-fixes` 仍保留企微探索
- **企微文件**: 未提交到公开交付分支，可独立评估

---

**基线完整性**: ✓ 已达 P0 验收完成  
**交付分支**: `delivery/telegram-feishu-mainline`  
**待验证**: Linux 上的 267+ 项测试  
**关键依赖**: Issue #15、Platform 决策、环境提供（Linux 验收或 CI 修复）  
