# DCOPSMonitor 工程还原与修复

源工程文件丢失后，从 `DCOPSMonitor.exe`（PyInstaller 打包，Python 3.13）中提取
字节码并完整还原出的可维护工程，在此基础上修复了网页改版导致的监控失效问题。

## 文件说明

| 文件 | 说明 |
|---|---|
| `main.py` | **主程序（修复版）**——在忠实还原的源码上加固了网页适配层 |
| `toast.py` | Windows 通知模块（纯 ctypes Balloon Tip，零依赖），原样还原 |
| `reference/original-main.py` | **忠实还原版**存档（与原 exe 字节码逐函数比对一致，仅留档审计用） |
| `config.example.json` | 配置模板（复制为 `config.json` 后修改，真实配置不入库） |
| `requirements.txt` | 依赖清单 |
| `DCOPSMonitor.spec` / `build.py` | PyInstaller 打包配置与一键打包脚本 |
| `diagnose.py` | **网页改版诊断工具**（改版后先跑这个） |
| `analyze_page.py` | 页面深度分析工具（导出控件结构，用于精确适配选择器） |
| `test/` | 新旧两版页面布局的自动化测试（mock 页面 + Playwright） |

> 注：`sounds/`（提示音）与 `config.json`（真实配置）为本地文件，不入库。
> 打包前需自备提示音文件（wav/mp3 均可，路径见 config）。

## 源码还原方法（简述）

1. `pyinstxtractor-ng` 解包 exe → 得到 `main.pyc`（Python 3.13 字节码）。
2. 反汇编全部代码对象（dis + 常量表 + 名称表）。
3. 人工重建源码，**用字节码比对闭环验证**：重建的 `main.py` 重新编译后，
   与原 `main.pyc` 逐函数对比 `co_code` / 常量 / 名称 / 变量名。
   除 3 处编译器 NOP 布局差异（原 exe 由早期 3.13 补丁版编译）与一处
   原文件本身就乱码的注释外，全部一致。
4. 逻辑语义逐条核对：托盘菜单、命令队列、告警轮次、基线升降、登录流、
   CDP 最小化、MCI 播放、ctypes Toast、PowerShell Toast 兜底等均与原版一致。

## 原版实现审查结论

- 整体结构清晰：监控线程 + 托盘线程 + 命令队列，配置热加载（每轮轮询重读 config.json）。
- 新工单检测用「基线数量 + 内容 sha1」双维度，能覆盖数量不变但内容更新的场景。
- 掉登录 / 页面异常 / 网络不通统一走 `_fail`，按失败次数换 3 档告警音 + 冷却时间。
- 发现的隐患（本次已修复）：
  1. **「自动刷新」按钮只认一个精确 CSS 选择器**——网站改版（class 变化）后点击失效；
  2. **表格行选择器固定 4 个**——改用新前端框架后一条都匹配不到；
  3. **行选择器失效时待办数会被错误清零**——基线被下调，下一轮又「超基线」造成误报循环；
  4. **翻页循环在页码不前进时会重复累加行**（无去重保护）；
  5. `App.refresh` 的托盘图标/标题更新逻辑正常（还原过程中已确认无误）。

## 本次修复内容

`main.py`（相对 `reference/original-main.py`）：

1. **「自动刷新」按钮改为文本识别**：先在所有可点击元素中按文本（可配置，
   `config.json` 新增 `"auto_refresh_text": "自动刷新"`）精确/包含匹配，
   找不到再退回旧版 `.el-button--success` 选择器。
2. **「自动刷新」作为开关控件开启一次**：JS 点击开启后检测按钮样式变化
   （变为 primary/is-active 等即视为已开启），已开启时不再重复点击打扰页面
   （每次运行最多尝试 3 次，避免反复 toggle）。
3. **每页条数纯 DOM 读取**：直接读下拉选项的 `selected` 标记或 `input.value`
   （Element-UI 的 input 文案在 value 属性里，innerText 恒为空），
   已是 100条/页 就完全不碰页面——零点击、零聚焦、零滚动，
   避免页面下翻影响数据展示。
4. **基线建立加门槛**：每轮轮询会检查「每页条数是否已切换为 100」
   （JS 返回 `setupDone`），未切换成功前不建立基线、不做告警判断——
   避免把切条数前看到的 10 条当成基线，切到 100 条后误报新工单。
5. **每页条数切换幂等**：先读当前条数标签，已是 100 就跳过，
   不再每轮轮询都打开下拉框改一次；任何交互后自动滚动回页顶。
6. **行选择器扩充**：新增 `.el-table__row`、Element-Plus 的 `tbody tr`、
   `[class*="table"] tbody tr` 泛化匹配等。
7. **分页总数兜底**：`.el-pagination__total` 失效时全页扫描「共 N 条」文本。
8. **翻页按钮兜底**：`.btn-next` 失效时按「下一页 / > / ›」等文本找按钮。
9. **翻页去重保护**：首行内容与上一页相同、或累计行数达到总数时立即停止。
10. **防改版误报**：分页显示有数据但一行都没匹配到时，记为「读取失败」
   （播放告警音提醒），而不是把待办清零。
11. 找不到刷新按钮时在日志中告警（只记一次），提示改用 `diagnose.py` 排查。

## 使用方式

### 直接源码运行

```bat
pip install -r requirements.txt
python main.py
```

第一次运行会弹出 Edge 窗口，登录 DCOPS 后自动最小化转入后台监控；
登录态保存在 `edge-profile/`，之后无需重复登录。

### 网页改版后如何排查

```bat
python diagnose.py
```

会打开页面、打印各选择器命中情况、列出页面上所有按钮文本，并把截图和
HTML 存到 `debug/` 目录。据此更新 `config.json` 的 `row_selector` /
`auto_refresh_text`，或直接改 `main.py` 里的 `EXTRACT_JS`。

### 重新打包 exe

```bat
pip install pyinstaller
copy /E /I ..\DCOPSMonitor\sounds sounds     # 首次打包需拷贝提示音
python build.py
```

产物在 `dist\DCOPSMonitor\`，结构与原版一致（exe + _internal + sounds + config.json）。

## 自动化测试

```bat
python test\test_extract.py
```

用模拟的「旧版 Element-UI 布局」和「改版后布局」两个页面验证采集逻辑，
当前两个布局都能正确采集 130 条（点击自动刷新 → 选 100条/页 → 翻页累加）。

## 新增配置项（可选，均有默认值）

| 键 | 默认 | 说明 |
|---|---|---|
| `auto_refresh_text` | `"自动刷新"` | 刷新按钮的按钮文案，网站改文案后改这里 |
| `auto_click_refresh` | `true` | 是否用真实鼠标点击刷新按钮（推荐保持开启） |
| `page_size` | `100` | 目标每页条数，切换成功后才会建立基线 |
| `row_selector` | `""` | 手动指定行选择器；设置后跳过自动翻页/条数切换/刷新点击逻辑 |
