# DCOPS 工单监控（DCOPS Monitor）

托盘常驻的待办工单监控工具：驱动系统自带的 Microsoft Edge 打开运维平台的待办
工单页面，轮询列表并做增量检测——**出现新工单立即播放提示音并弹出 Windows 系统
通知**；掉登录、页面异常、网络不通时按次数分级播放告警音提醒。

> 本仓库的源码是从原始打包产物（PyInstaller exe）完整还原并修复的可维护工程。
> 原始工程的 `__pycache__` 已找回，经字节码逐函数比对验证：还原代码与原始源码
> 语义完全一致（详见文末「工程重建说明」）。

## 技术架构

程序分两层，职责严格分离：

| 层 | 实现 | 职责 |
|---|---|---|
| **浏览器层** | Playwright（启动/控制浏览器） | 启动系统 Edge、打开与导航页面、**注入 JavaScript 并取回采集结果**。只做这三件事，**不模拟任何鼠标/键盘输入** |
| **页面交互层** | 页面内注入的 JavaScript（`main.py` 中的 `EXTRACT_JS`） | 所有控件操作——开启「自动刷新」、切换每页条数、翻页——全部是页面 DOM 上的 `element.click()`，与鼠标无关，**不会移动焦点、不会滚动页面** |

> 注意区分：本工具从未使用"模拟真实鼠标点击"（Playwright 的 `locator.click()`
> 等输入模拟 API）。曾短暂引入过该方案，因会导致页面滚动且点击无效，已彻底移除。

## 功能特性

- **托盘常驻**：任务栏图标按状态变色——绿色正常 / 红色异常 / 灰色暂停 / 蓝色启动中，
  悬停显示当前状态与待办数
- **登录一次长期有效**：使用独立的 Edge 配置目录（`edge-profile/`），登录态不丢失；
  掉登录时自动弹出窗口让你重新登录，完成后自动最小化转入后台
- **新工单检测（双维度）**：待办数量超过基线，或数量不变但内容出现新条目（内容
  sha1 比对），都能触发提醒
- **分级提醒**：
  - 新工单：第 1/2/3+ 轮分别播放 `new_ticket` / `new_ticket2` / `confirm_ticket` 提示音
  - 故障：第 1/2/3+ 次分别播放 `alarm` / `second_alarm` / `third_alarm` 告警音，
    并带冷却时间防轰炸
  - 恢复正常时弹出「✅ 监控已恢复」通知
- **通知**：纯 ctypes 的 Windows Balloon Tip（通知中心 Toast），无第三方依赖；
  失败时自动退回 PowerShell WinRT 方案
- **提示音**：wav / mp3 均可，路径在 `config.json` 中配置
- **网页自适应**：自动开启「自动刷新」控件、读取分页总数、切换每页 100 条、
  多框架表格选择器（Element-UI / Element-Plus / AntD / iView / 泛化匹配），
  以上页面操作全部通过注入 JS 完成

## 快速开始

### 运行打包版（Releases 下载）

仓库不直接存放 exe，打包版从 [Releases](../../releases) 页面下载：
下载 `DCOPSMonitorV6.zip`，解压到任意目录（保持 exe 与 `_internal` 在一起），
双击运行 `DCOPSMonitor\DCOPSMonitor.exe`：

1. 弹出 Edge 窗口打开待办页面，请在窗口中完成登录
2. 登录成功后窗口自动最小化到任务栏，转入后台监控
3. 之后每次启动直接复用登录态，无需重复登录

> 打包版也可以自己构建：见下方「打包」章节（`python build.py`）。

### 源码运行

```bat
pip install -r requirements.txt
python main.py
```

需要 Windows + Microsoft Edge（Win10/11 一般自带）。

### 托盘菜单

| 菜单项 | 作用 |
|---|---|
| 状态行 | 显示「正常 / 异常 / 暂停」与当前待办数 |
| ✅ 确认新工单 | 停止持续提醒，把基线更新为当前待办数 |
| 暂停 / 恢复监控 | 临时挂起轮询 |
| 立即检查一次 | 跳过等待间隔马上轮询 |
| 登录 / 修复登录 | 手动弹出浏览器重新登录 |
| 测试项 | 试听各轮提示音 / 测试系统通知 |
| 打开监控页面 / 配置 / 日志 | 快捷打开对应文件 |
| 导出页面快照(调试) | 把当前页面截图+HTML 存到 `debug/`，用于改版排查 |
| 退出 | 关闭浏览器并退出程序 |

### 配置说明（config.json）

首次运行自动生成默认配置，改完保存即生效（每轮轮询都会重新读取，无需重启）：

| 键 | 默认 | 说明 |
|---|---|---|
| `url` | （必填） | 待办工单页面地址 |
| `poll_interval_seconds` | `30` | 轮询间隔（秒） |
| `alarm_cooldown_seconds` | `60` | 故障告警音冷却时间（秒） |
| `page_load_timeout_seconds` | `60` | 页面加载超时（秒） |
| `new_ticket_sound` 等 | `sounds/...` | 三轮新工单提示音 + 三次故障告警音路径 |
| `row_selector` | `""` | 手动指定表格行选择器；设置后跳过自动适配逻辑 |
| `auto_refresh_text` | `"自动刷新"` | 页面上自动刷新控件的按钮文案 |
| `auto_click_refresh` | `true` | 是否自动开启页面上的自动刷新控件 |
| `page_size` | `100` | 目标每页条数，切换成功后才会建立基线 |
| `login_url_keywords` | `["login", ...]` | 判定"跳到了登录页"的 URL 关键词 |
| `ignore_row_keywords` | `["暂无数据", ...]` | 忽略包含这些关键词的表格行 |
| `headless` | `false` | 无头模式（登录/排障时建议关） |
| `minimize_window` | `true` | 启动后把监控窗口最小化到任务栏 |

### 告警与确认

- 出现新工单：提示音 + 通知「🆕 新工单 (+N)」，之后每轮继续提醒（换下一轮提示音），
  处理完在托盘点「✅ 确认新工单」即可停止
- 待办回落到基线：自动解除告警
- 监控异常（掉登录/页面异常/网络不通）：告警音 + 通知「⚠️ 监控异常」，恢复后自动通知

## 网页改版后怎么办

页面改版导致选择器失效时的排查路径：

```bat
python diagnose.py        # 打开页面，打印各选择器命中情况 + 页面上全部按钮文案
python analyze_page.py    # 抓取页面源码，导出「自动刷新」控件 / 分页 / 表格的 outerHTML
```

产物在 `debug/` 目录。据此修改 `config.json` 的 `auto_refresh_text` / `row_selector`，
或直接调整 `main.py` 中的 `EXTRACT_JS`（针对页面结构的适配逻辑都在这一个 JS 里）。

内置的防误报保护：分页显示有数据但行选择器一条都匹配不到时，按「读取失败」告警，
而不是把待办清零——避免基线被错误下调造成"清零→超基线"的误报循环。

## 自动化测试

```bat
python test/test_extract.py
```

用两个模拟页面（旧版 Element-UI 布局 + 改版后布局）验证采集逻辑：
自动刷新开启 → 100条/页切换 → 翻页累加 → 幂等性 → 基线门槛。

## 打包

```bat
pip install pyinstaller
python build.py     # 需自备 sounds/ 提示音目录与 config.json
python add_ucrt.py dist/DCOPSMonitor    # 可选：目标机缺 UCRT 运行库时铺入 CRT DLL
```

`add_ucrt.py` 源自原始工程：把 `C:\Windows\System32\downlevel` 下的
`ucrtbase.dll` / `api-ms-win-crt-*.dll` 复制进产物 `_internal`，解决目标机
"Failed to load Python DLL ... 找不到指定的模块" 问题，实现零外部依赖部署。

## 工程重建说明（本项目由来）

原始工程开发于 2026 年 8 月（main.py + toast.py + add_ucrt.py，PyInstaller 打包，
V4 → V5 两个发布版本），此后源码丢失，只剩打包产物。本仓库的重建过程：

1. **逆向**：`pyinstxtractor` 解包 exe → 反汇编 `main.pyc`（Python 3.13 字节码，
   5908 行）与 PYZ 内的 `toast.pyc` → 人工重建全部源码。
2. **验证**：重建源码重新编译后与 exe 内嵌字节码逐函数对比 `co_code` / 常量 /
   名称 / 变量名，闭环修正。
3. **原工程找回后的复核**：找回原始 `__pycache__` 后做了三方比对——
   - 原始源码字节码 与 exe 内嵌字节码：**50/50 函数完全一致**
     （证明当初逆向的基准无误；现役部署的 exe 与 V5 为同一份源码的两次打包）
   - 忠实还原版 vs 原始源码：47/50 字节码一致，其余 3 个函数仅为编译器 NOP
     布局差异（语义已逐条核对等价）
   - `toast.py`：原始源码、exe、还原版三者语义一致
4. **修复**：在还原版基础上修复了网页改版适配与若干隐患（见下）。

### 相对原始源码的改动清单

| 位置 | 改动 |
|---|---|
| `EXTRACT_JS`（main.py） | 刷新控件文本识别+开启状态检测；条数改为纯 DOM 读取（`selected` 项 / `input.value`）；行选择器扩充；分页总数与翻页按钮文本兜底；翻页去重；交互后回页顶 |
| `Monitor.__init__` | 新增刷新控件 JS 点击的尝试计数（上限 3 次，防反复 toggle） |
| `Monitor._extract` | 刷新控件有限次开启策略、参数化传递 |
| `Monitor._poll` | 基线建立门槛（`setupDone`）；空行防误报保护 |
| `Monitor._login_flow` / `_minimize_window` | 还原核对中确认的原始语义（与原始源码一致） |

### 原始版本谱系

| 时间 | 版本 |
|---|---|
| 2026-07-25 | sounds 提示音素材 |
| 2026-08-10 | V4 发布 |
| 2026-08-12 11:50 | dist 构建（与 V5 同一构建产物） |
| 2026-08-12 15:37 | V5 发布（最终版本） |

> 提示：仓库若要公开分享，请先脱敏 `main.py` / `reference/` 中的内部域名与
> 平台上下文，并确认相关合规要求。

## License

见 [LICENSE](LICENSE)。
