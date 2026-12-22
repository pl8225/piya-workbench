# Piya Workbench

原生的本地任务面板。把智能体、项目任务和最近变化分开，不把历史记录误算成正在运行的智能体。第三方独立项目，与 OpenAI 或任何助手平台无隶属关系。

## 快速开始

安装带 Tk 和 SQLite 的 Python 3.9+。在 Windows 双击 **Launch.cmd**，或在项目目录运行：

```sh
python workbench.py --demo
python workbench.py --data-dir ./local-state
```

第一条打开隔离的合成示例，退出后清理；第二条打开实际面板。无快照时显示空态，不伪造进度。通过 `--snapshot FILE` 指定只读输入。Linux 上如缺少 Tk，请安装对应发行版的 Python Tk 包。

## 数据与边界

默认数据在当前用户的应用数据目录（Windows: LOCALAPPDATA，其他系统: XDG_STATE_HOME 或 ~/.local/state）。每 750 ms 检查本地快照变化；“立即刷新”只重读文件，不查询平台。无法读取时保留上一次数据并标明异常。“来源更新时间”不是最新活跃心跳。模型和思考等级由真实来源报告；缺少时显示破折号。历史仅记最近 100 次观察到的变化的时间、摘要指纹和条目数量，不记录提示词。运行目录和历史文件请勿提交。

输入 UTF-8 JSON，版本 1；示例为匿名合成数据：

```json
{"schema_version":1,"updated_at":"2026-01-01T00:00:00Z","agents":[],"tasks":[{"name":"示例检查","state":"waiting","summary":"等待测试数据"}]}
```

状态为 waiting/running/completed/blocked。可选 model、effort、summary 为文本。写入方应当先写临时文件、校验后原子替换，避免读到半份数据。快照最多 2 MiB。工作台不读取聊天、不接触账号 token、不获取内部接口，不发起模型调用、不远程控制设备。平台派发仍需已有受支持的执行器，不能以本地记录冒充真实调用；本地队列不是平台智能体的管理权限。

## 验证

```sh
python -m unittest discover -s tests -v
python workbench.py --demo --smoke
```

第二条需要桌面环境，用隐藏原生窗口验证 Tk 渲染与切换。它不等同于多显示器实机清晰度验收。

MIT，见 LICENSE。

### 调度与执行记录

可选：`python workbench.py --snapshot snapshot.json --plan plan.json --events events.json`。只读取你明确提供的本地文件，计划页中实际模型/强度只显示回执字段（不会把推荐值当成已调用）。执行记录接受按先后顺序排列的脱敏事件数组，例如 `[{"recorded_at":"2026-01-01T00:00:00Z","worker":"demo","task":"layout","action":"检查排版","summary":"模拟用例通过"}]`。选择行可以查看结果摘要。页面不扫描终端或会话，不执行示例命令，不自动打开证据路径。不要导入密钥、原始终端输出或私人日志。每份本地导出最多 2 MiB/3000 行。

## 从队列到面板（合成验证）

在项目根目录运行以下命令。演示数据库、导出与历史都放在忽略的本地目录，建议第一次使用空目录。

```sh
python -c "from pathlib import Path; Path('local-state').mkdir(exist_ok=True)"
python coordinator.py --db local-state/demo.sqlite add examples/tasks.json
python coordinator.py --db local-state/demo.sqlite plan --out local-state/plan.json
python workbench.py --data-dir local-state --plan local-state/plan.json
```

没有可信运行时观测，第一份计划不会推荐派发。调度页直接读取计划中的任务，执行记录默认取同一计划的 recent_events，无需手工另做 JSON。可选 --events 可代替此来源。面板仅展示**收到的动作与结果**，不是逐条终端监控；点击行看摘要。推荐计划过期后不再显示仍可派发。示例、本地计划和回执并不启动任何付费模型。依赖、资源占用、审批、验收、外部派发器的接入要求，见 [调度器手册](docs/coordinator.md)。
