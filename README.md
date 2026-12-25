# Antigravity Task Panel（`antigravity` 分支）

面向 Windows 桌面版 **Antigravity 2.0** 的轻量化、点击穿透实时任务进度浮层（当前版本：`0.3.0`）。

![右侧概览下方展开清单全窗高清预览](preview.png)

### 收起侧栏：输入框工具栏胶囊模式

![输入框工具栏胶囊全窗高清预览](preview-composer.png)

### 蜂群 / 多子代理：稳定分组与无焦点 `‹ 1/N ›` 切换

![蜂群左右切换控件深浅色预览](swarm-switcher.png)

| 右侧「概览」展开卡片 | 输入框胶囊 | 浅色主题 |
| :---: | :---: | :---: |
| <img src="sidebar.png" width="280" alt="右侧概览下方四步清单"> | <img src="toolbar.png" width="280" alt="输入框工具栏紧凑进度胶囊"> | <img src="sidebar-light.png" width="280" alt="浅色主题卡片"> |

### 与 Codex Task Panel（`main` 分支）渲染对比

![Codex 与 Antigravity 真实 GDI+ 渲染对比](compare.png)

## 核心特性

- **按前台窗口严格绑定（零串屏）**：只读查询本地 `conversation_summaries.db`（`?mode=ro` + `PRAGMA query_only=ON`，绝不读取消息正文）及 `annotations/<id>.pbtxt` 标题，严格匹配当前前台窗口所属对话；新建空白对话、无关窗口或标题重名歧义时自动隐藏（fail-closed），绝不把后台其他对话的任务弹到当前窗口。
- **蜂群稳定分组与无焦点切换**：自动将同一主对话下的所有子代理/蜂群成员（含多层嵌套）按固定创建顺序归组，默认锁定在「主控」，不再随成员日志刷新左闪右闪。仅覆盖 `‹` / `›` 两个箭头的微型 `ClickZone` 热区采用 `WS_EX_NOACTIVATE` + `MA_NOACTIVATE`，点击或滚轮均可切换成员且**绝不抢输入框焦点**；卡片其余区域保持 100% 点击穿透。
- **零额外点击、自动贴合布局**：右侧「概览」卡片展开且下方有足够空间时，完整清单卡片与「概览」等宽垂直对齐；打开右侧文档/预览或收起侧栏时，当前步骤自动切回输入框下方工具栏空隙。
- **空闲零内存占用**：无常驻 MCP 服务或守护进程。仅在对话活跃期间由 Antigravity 生命周期钩子按需拉起单个 `pythonw.exe -I -B -S` 浮层，全部完成后约 `3.2s` 淡出并自动退出（关闭主窗口或超过 `15` 分钟无更新也会自动退出）。
- **原生数据源与安全边界**：仅注册 `SessionStart`、`PreInvocation`、`PostToolUse`、`PostInvocation`、`Stop`（**绝不注册 `PreToolUse`**，不影响原有审批策略），配合 Win32 `WakeEvent` 与 `(size, mtime_ns)` 尾读缓存实现即时响应。
- **默认中文与硬截断防遮挡**：内建全量工具中文标签与「执行工具」兜底，忽略元工具覆盖；Python 端按完整候选字符串（含省略号及中英混排字体回退）测量宽度，与右侧计数之间始终保留安全间距。

## 0.3.0 更新

- **兼容 Antigravity 2.0 浮层 `Overview` 与安全降级**：拆解浮层身份豁免与停靠几何门禁；窄窗、滑入动画、过长展开或双浮层交叉期间不再误阻断整板，而是自然降级到输入框胶囊模式（真实模态弹窗与 `alertdialog` 仍阻断）。
- **全表前缀 / 截断防串屏与缓存加固**：窗口标题匹配在全部 root 对话（含非活跃对话）内执行前缀与 28 字截断冲突检测（fail-closed）；`.pbtxt` 原地改名及时失效缓存，SQLite 瞬时锁超时回退上一份可用索引，支持通过 `conversation_parents` 拉取祖先。
- **并发锁与退避重试**：`hook_bridge.py` 增加每对话字节锁（`msvcrt.locking`）、读失败不覆写保护、单调防回退与 Windows `os.replace` 多档退避重试；活跃组保留超期旧已完成成员并剔除过期 `running` 成员。
- **蜂群防抖与 `Locator` 线程安全**：`Locator` 加锁并杜绝跨对话 / 跨配置 `Place` 复用与 `misses` 串染；`pinned` 成员单帧缺失不覆写回主控；`Popup` 在布局不变时复用 `Surface`、保留未完成的 `0.19s` 对勾动画并将到达帧纳入 `1/48` 节流；`ClickZone` 过滤孤立松开事件并在淡出结束时隐藏。
- **区分「回合结束等待后台任务」与「真正已完成」**：`Stop` 后若数据库仍报告 `not_fully_idle=1` 且步骤未全部完成（或未调用 `update_steps`），保持浮层显示并标记 `等待后台`（结合 `.system_generated/tasks/*.log` 最新 `mtime` 刷新活跃度）；全完成或 `not_fully_idle=0`（含 `swarm_wait` 停泊）仍按 `FINISH_HOLD` 正常淡出退出。

## 环境要求

- Windows 系统，**64 位 Python 3.11 及以上**（需包含 `pythonw.exe`）。
- 零第三方 pip 依赖、无需管理员权限、无任何网络监听端口。

## 安装

```console
py -3 -I -B -S -X utf8 setup_panel.py probe
py -3 -I -B -S -X utf8 setup_panel.py install --dry-run --with-rule
py -3 -I -B -S -X utf8 setup_panel.py install --with-rule
py -3 -I -B -S -X utf8 setup_panel.py check
```

如需将运行时状态、备份和可选 `anchors.json` 放到 `%LOCALAPPDATA%\antigravity-task-panel` 以外的位置，请传入 `--data-dir <路径>`（或设置环境变量 `AGY_PANEL_DATA`）；如自定义了 Antigravity 数据目录，可设置 `AGY_HOME`。

可选配置位于 `<data_dir>\anchors.json`：

- `mode`: `"auto"`（默认）| `"strip_only"` | `"rail_only"` | `"corner"`
- `theme`: `"auto"`（默认）| `"dark"` | `"light"`
- `allow_corner_fallback`: `false`
- `overview_gap`: `12`
- `toolbar_max_width`: `380`

## 卸载

```console
py -3 -I -B -S -X utf8 setup_panel.py uninstall --dry-run
py -3 -I -B -S -X utf8 setup_panel.py uninstall
```

卸载仅移除 `~/.gemini/config/hooks.json` 中的 `"antigravity-task-panel"` 键以及 `~/.gemini/config/rules/live-task-panel.md`，不会影响其他钩子（如 `ai-memory`）或自定义规则；修改前备份保存在 `<data_dir>\backups\`。

## 隐私说明

无网络监听、无遥测上报、无外部依赖。`hook_bridge.py` 不会保存 `lastUserInput`、原始命令 `CommandLine` 或文件内容，仅在任务活跃期间保存最小会话状态并自动清理过期文件与异常 `.tmp`；读取本地索引数据库时仅查询 `conversation_id`、`title`、`preview`、`agent_name`、`parent_conversation_id`、`status` 与 `not_fully_idle` 元数据列。

## 测试

运行完整 Windows 测试套件（**30 项**，覆盖安装/卸载/冲突保护、钩子子进程协议与并发锁/重试/单调防回退/脱敏、实时出现/更新/超时/淡出/消失与进程自退出、回合结束等待后台任务与 `tasks/*.log` 活跃度续期、中文工具兜底与元工具忽略、全表窗口标题严格绑定与前缀/截断防串屏、DB 锁兜底与 `.pbtxt` 缓存失效、蜂群稳定分组与嵌套归组、`Overview` 浮层解耦降级、`Locator` 线程安全、`pinned` 防瞬时覆盖、`Surface` 复用与对勾动画保留、无焦点 `ClickZone` 窗口标志、混合脚本截断防重叠、深浅双色 GDI+ 原生渲染等）：

```console
py -3 -I -B -S -X utf8 test_panel.py -v
```

[使用许可协议](LICENSE)
