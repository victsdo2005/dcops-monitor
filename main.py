"""
DCOPS 待办工单监控
- 托盘常驻，Playwright 驱动 Edge（专属配置目录，登录一次长期有效）
- 每 poll_interval 秒轮询待办列表，发现新工单 -> 播放提示音 + Win11 通知
- 轮询失败（掉登录/页面异常/网络不通）-> 每隔 alarm_cooldown 秒播放告警音 + 通知
- 提示音在 config.json 中配置，支持 wav / mp3
"""

import ctypes
import hashlib
import json
import logging
import os
import queue
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from logging.handlers import RotatingFileHandler

# Windows 通知：优先用自带的纯 ctypes 模块，失败则退回 PowerShell
try:
    from toast import toast as _ctypes_toast, cleanup as _toast_cleanup
    _TOAST_OK = True
except Exception as _e:
    _TOAST_OK = False
    _TOAST_ERR = str(_e)

    def _ctypes_toast(*a, **kw):
        return False

    def _toast_cleanup():
        pass


# 基准目录：打包后取 exe 所在目录，源码运行取本文件所在目录
if getattr(sys, 'frozen', False):
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
os.chdir(BASE_DIR)

# 打包为 windowed 程序时 stdout/stderr 为 None，重定向到 devnull 防止报错
_HAS_CONSOLE = sys.stdout is not None
if sys.stdout is None:
    sys.stdout = open(os.devnull, 'w', encoding='utf-8')
if sys.stderr is None:
    sys.stderr = open(os.devnull, 'w', encoding='utf-8')

CONFIG_PATH = os.path.join(BASE_DIR, 'config.json')
STATE_PATH = os.path.join(BASE_DIR, 'state.json')
LOG_PATH = os.path.join(BASE_DIR, 'monitor.log')
PROFILE_DIR = os.path.join(BASE_DIR, 'edge-profile')
DEBUG_DIR = os.path.join(BASE_DIR, 'debug')

DEFAULT_CONFIG = {
    'url': 'https://dcops.idc.tencent.com/operateManage/business/agency',
    'poll_interval_seconds': 30,
    'alarm_cooldown_seconds': 60,
    'page_load_timeout_seconds': 60,
    'new_ticket_sound': 'sounds/new_ticket.wav',
    'new_ticket2_sound': 'sounds/new_ticket2.mp3',
    'confirm_ticket_sound': 'sounds/confirm_ticket.mp3',
    'alarm_sound': 'sounds/alarm.wav',
    'second_alarm_sound': 'sounds/second_alarm.mp3',
    'third_alarm_sound': 'sounds/third_alarm.mp3',
    'row_selector': '',
    'auto_refresh_text': '自动刷新',
    'auto_click_refresh': True,
    'page_size': 100,
    'login_url_keywords': ['login', 'passport', 'oauth', 'sso', 'auth', 'ioa'],
    'ignore_row_keywords': ['暂无数据', '无数据', 'No Data'],
    'headless': False,
    'minimize_window': True,
}

log = logging.getLogger('dcops')
log.setLevel(logging.INFO)


def setup_logging():
    """初始化文件日志；目标目录不可写时退回 %TEMP%，绝不因日志初始化拖垮启动。"""
    fmt = logging.Formatter('%(asctime)s [%(levelname)s] %(message)s')
    try:
        h = RotatingFileHandler(LOG_PATH, maxBytes=2097152, backupCount=2, encoding='utf-8')
        h.setFormatter(fmt)
        log.addHandler(h)
        return
    except Exception:
        pass
    try:
        import tempfile
        alt = os.path.join(tempfile.gettempdir(), 'dcops_monitor.log')
        h = RotatingFileHandler(alt, maxBytes=2097152, backupCount=2, encoding='utf-8')
        h.setFormatter(fmt)
        log.addHandler(h)
        log.error('无法写入 %s，日志改用 %s', LOG_PATH, alt)
    except Exception:
        pass


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        if os.path.exists(CONFIG_PATH):
            with open(CONFIG_PATH, 'r', encoding='utf-8') as f:
                cfg.update(json.load(f))
    except Exception as e:
        log.error('读取配置失败，使用默认配置: %s', e)
    return cfg


def save_default_config_if_missing():
    if not os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
            json.dump(DEFAULT_CONFIG, f, ensure_ascii=False, indent=2)


def load_state():
    try:
        if os.path.exists(STATE_PATH):
            with open(STATE_PATH, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception:
        pass
    return {'seen': []}


def save_state(state):
    try:
        with open(STATE_PATH, 'w', encoding='utf-8') as f:
            json.dump(state, f, ensure_ascii=False)
    except Exception as e:
        log.error('保存状态失败: %s', e)


def _mci(cmd):
    buf = ctypes.create_unicode_buffer(255)
    ctypes.windll.winmm.mciSendStringW(cmd, buf, 254, 0)


def play_sound(path):
    try:
        p = os.path.abspath(os.path.join(BASE_DIR, path)) if not os.path.isabs(path) else path
        if not os.path.exists(p):
            log.error('提示音文件不存在: %s', p)
            return
        alias = 'dcops_snd'
        _mci(f'close {alias}')
        ext = os.path.splitext(p)[1].lower()
        type_part = ' type mpegvideo' if ext in ('.mp3',) else ''
        _mci(f'open "{p}"{type_part} alias {alias}')
        _mci(f'play {alias}')
    except Exception as e:
        log.error('播放提示音失败: %s', e)


# Windows PowerShell 的 AUMID（用于 Toast 通知归属显示）
_PS_AUMID = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\\WindowsPowerShell\\v1.0\\powershell.exe'


def _xml_escape(s):
    return str(s).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;') \
                 .replace('"', '&quot;').replace("'", '&apos;').replace('$', '').replace('`', '')


def _ps_toast(title, msg):
    """兜底方案：通过 PowerShell WinRT API 发 Toast。PS 5.1 可能失败。"""
    try:
        t, m = _xml_escape(title), _xml_escape(msg)

        import tempfile
        ps_script = (
            "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null\n"
            "$x = New-Object Windows.Data.Xml.Dom.XmlDocument\n"
            "$x.LoadXml('<toast><visual><binding template=\"ToastGeneric\"><text>"
            f"{t}"
            "</text><text>"
            f"{m}"
            "</text></binding></visual><audio silent=\"true\"/></toast>')\n"
            "$tn = New-Object Windows.UI.Notifications.ToastNotification $x\n"
            "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('"
            f"{_PS_AUMID}"
            "').Show($tn)\n"
        )

        fd, ps_path = tempfile.mkstemp(suffix='.ps1', prefix='dcops_toast_')
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(ps_script)
        subprocess.Popen(
            ['powershell', '-NoProfile', '-NonInteractive', '-WindowStyle', 'Hidden',
             '-ExecutionPolicy', 'Bypass', '-File', ps_path],
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        threading.Timer(10, lambda: _safe_remove(ps_path)).start()
    except Exception as e:
        log.error('PowerShell Toast 兜底失败: %s', e)


def _safe_remove(path):
    try:
        os.remove(path)
    except Exception:
        pass


def toast(title, msg):
    """发送 Windows 系统通知。

    优先用纯 ctypes Balloon Tip（稳定、无依赖）；
    若 ctypes 模块未加载成功，退回 PowerShell WinRT 方案。
    """
    if _TOAST_OK:
        ok = _ctypes_toast(title, msg)
        if ok:
            return
        log.warning('ctypes Toast 失败，尝试 PowerShell 兜底')
    else:
        log.debug('ctypes Toast 模块未加载: %s', _TOAST_ERR)
    _ps_toast(title, msg)


def fatal_report(title, detail):
    """写 crash.txt + 用 MessageBox 直接弹错（不依赖 powershell/toast，早期崩溃也可用）"""
    try:
        with open(os.path.join(BASE_DIR, 'crash.txt'), 'w', encoding='utf-8') as f:
            f.write(f'{title}\n\n{detail}\n')
    except Exception:
        pass
    log.error('致命错误: %s | %s', title, str(detail)[:300])
    try:
        ctypes.windll.user32.MessageBoxW(
            0, f'{title}\n\n{str(detail)[:800]}\n\n详情见 crash.txt', 'DCOPS 监控 - 启动失败', 16)
    except Exception:
        try:
            toast(title, str(detail)[:120])
        except Exception:
            pass


def find_edge():
    """在常见安装路径/注册表中查找 Microsoft Edge，返回路径或 None。"""
    cands = []
    for env in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA'):
        root = os.environ.get(env)
        if not root:
            continue
        cands.append(os.path.join(root, 'Microsoft\\Edge\\Application\\msedge.exe'))
    for c in cands:
        if os.path.exists(c):
            return c
    try:
        import winreg
        for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(hive, 'SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\msedge.exe') as k:
                    p, _ = winreg.QueryValueEx(k, None)
                    if p and os.path.exists(p):
                        return p
            except OSError:
                continue
    except Exception:
        pass
    return None


def preflight_check():
    """启动前环境检查；失败时调用 fatal_report 并返回错误字符串（None 表示通过）。"""
    edge = find_edge()
    if not edge:
        return ('未检测到 Microsoft Edge 浏览器',
                '本工具复用系统自带的 Microsoft Edge 来打开监控页面。\n'
                '请在这台电脑上安装 Microsoft Edge（Win10/11 一般自带），然后重试。\n'
                '已查找常见安装路径与注册表，均未找到 msedge.exe。')
    try:
        import playwright.sync_api
    except Exception as e:
        return ('Playwright 组件加载失败',
                f'内置的 Playwright 驱动未能加载：{e}\n'
                '请确认是完整拷贝了整个 DCOPSMonitor 文件夹（含 _internal 子目录），而不是只拷了单个 exe。')
    log.info('预检通过: Edge=%s', edge)
    return None


EXTRACT_JS = """
async ({sel: customSelector, refreshText, shouldClickRefresh, pageSize}) => {
  const clean = t => (t || '').replace(/\\s+/g, ' ').trim();
  const visible = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const enabled = cls => /--primary|--success|is-active|is-checked|is-selected/.test(cls);
  let rows = [], mode = 'none';
  let totalCount = 0;
  refreshText = refreshText || '自动刷新';
  pageSize = pageSize || 100;

  // 行选择器：覆盖 Element-UI / Element-Plus / AntD / iView，以及兜底的泛化匹配
  const sels = customSelector
    ? [customSelector]
    : ['.el-table__body-wrapper table tbody tr',
       '.el-table__body-wrapper tbody tr',
       '.el-table__row',
       '.ant-table-tbody > tr',
       '.ivu-table-tbody tr',
       '[class*="table"] tbody tr',
       'table tbody tr'];

  function collectCurrentPage() {
    for (const s of sels) {
      const els = [...document.querySelectorAll(s)].filter(e => visible(e) && clean(e.innerText));
      if (els.length) {
        els.forEach(e => rows.push(clean(e.innerText)));
        mode = s;
        return true;
      }
    }
    return false;
  }

  // 纯 DOM 读取当前每页条数：零点击、零聚焦、零滚动
  // 依据真实页面结构：<li class="el-select-dropdown__item selected">100条/页</li>
  // 下拉 popper 始终存在于 DOM 中（隐藏态），无需展开即可读选中项
  function readSizeLabel() {
    const items = [...document.querySelectorAll('.el-select-dropdown__item')]
      .filter(li => /条\\s*\\/\\s*页/.test(clean(li.innerText)));
    const sel = items.find(li => /selected|is-active|active/.test(li.className.toString()));
    if (sel) return clean(sel.innerText);
    // 兜底1：Element-UI 把选中文案放在 input 的 value 属性（innerText 恒为空）
    const inp = document.querySelector('.el-pagination__sizes input.el-input__inner');
    if (inp && inp.value) return clean(inp.value);
    // 兜底2：非 input 渲染（自研组件等）读 innerText
    const el = document.querySelector('.el-pagination__sizes .el-select .el-input__inner')
      || document.querySelector('.el-pagination__sizes .el-select__wrapper');
    return el ? clean(el.value || el.innerText) : '';
  }

  // ---- 定位「自动刷新」控件（依据真实源码：el-button--default el-button--mini + el-icon-refresh）----
  const btnCandidates = [...document.querySelectorAll(
    'button, .el-button, [role="button"], a, span, div')].filter(visible);
  let refreshBtn = btnCandidates.find(b =>
    clean(b.innerText) === refreshText && !/is-disabled/.test(b.className.toString()));
  if (!refreshBtn) {
    refreshBtn = btnCandidates.find(b =>
      clean(b.innerText).includes(refreshText) && !/is-disabled/.test(b.className.toString()));
  }
  if (!refreshBtn) {
    const legacy = document.querySelector('.el-button.el-button--success.el-button--small');
    if (legacy && clean(legacy.innerText) === refreshText) refreshBtn = legacy;
  }

  let refreshOn = false, refreshClicked = false, refreshCls = '';
  if (refreshBtn) {
    refreshCls = refreshBtn.className.toString();
    refreshOn = enabled(refreshCls);
    if (!refreshOn && shouldClickRefresh) {
      // 尚未开启 -> JS 点击开启（合成事件对 Element-UI @click 有效，且不滚动页面）
      refreshBtn.click();
      refreshClicked = true;
      await new Promise(r => setTimeout(r, 1000));
      refreshCls = refreshBtn.className.toString();
      refreshOn = enabled(refreshCls);
    } else if (refreshOn) {
      // 已开启：页面会自行定时刷新，稍等数据更新
      await new Promise(r => setTimeout(r, 300));
    }
  }

  // ---- 从分页组件提取总数（.el-pagination__total -> 全页文本兜底）----
  const totalEl = document.querySelector('.el-pagination__total')
    || document.querySelector('.el-pagination');
  if (totalEl) {
    const m = clean(totalEl.innerText).match(/(?:共|Total|total)\\s*(\\d+)\\s*(?:条|条数据)?/);
    if (m) totalCount = parseInt(m[1]);
  }
  if (!totalCount) {
    for (const el of [...document.querySelectorAll('span,div,li,td,p')].filter(visible)) {
      const t = clean(el.innerText);
      if (t.length > 30 || /条\\s*[/／]页/.test(t)) continue;
      const m = t.match(/(?:共|Total)\\s*(\\d+)\\s*条/);
      if (m && parseInt(m[1]) > 0) { totalCount = parseInt(m[1]); break; }
    }
  }

  // ---- 每页条数切换（仅在读取到的条数不是目标值时才点击，切完滚回页顶）----
  let sizeLabel = readSizeLabel();
  let setupDone = true;
  let interacted = refreshClicked;
  if (!customSelector) {
    const sizeInput = document.querySelector('.el-pagination__sizes .el-select .el-input__inner')
      || document.querySelector('.el-pagination__sizes .el-select__wrapper');
    if (sizeInput) {
      sizeLabel = readSizeLabel();
      if (sizeLabel && sizeLabel.includes(String(pageSize))) {
        setupDone = true;   // 已是目标条数，不动页面
      } else {
        sizeInput.click();
        await new Promise(r => setTimeout(r, 400));
        const opt = [...document.querySelectorAll('.el-select-dropdown__item, .el-select-dropdown li')]
          .filter(visible)
          .find(o => clean(o.innerText).includes(String(pageSize)));
        if (opt) {
          opt.click();
          interacted = true;
          await new Promise(r => setTimeout(r, 1200));
        }
        sizeLabel = readSizeLabel();
        setupDone = !!(sizeLabel && sizeLabel.includes(String(pageSize)));
      }
    }
    // 无条数选择器 -> setupDone 保持 true
  }

  // 任何交互后把页面滚回顶部，避免下翻状态影响数据渲染
  if (interacted) {
    window.scrollTo(0, 0);
    document.documentElement.scrollTop = 0;
  }

  // 收集当前页数据
  collectCurrentPage();

  // 如果选了100条/页后仍有分页（totalCount > rows.length），逐页翻页累加
  if (!customSelector && totalCount > rows.length && rows.length > 0) {
    const maxPages = 50;
    const nextTexts = ['下一页', '>', '›', '»', 'next', 'Next'];
    let allRows = [...rows];
    let prevFirst = rows.length ? rows[0] : null;
    for (let p = 2; p <= maxPages; p++) {
      let nextBtn = document.querySelector('.el-pagination .btn-next')
        || document.querySelector('.el-pagination button.btn-next')
        || document.querySelector('.el-pager li.btn-next');
      if (!nextBtn) {
        nextBtn = [...document.querySelectorAll('button, div, span, a, li')].filter(visible)
          .find(b => b.children.length === 0 && clean(b.innerText).length <= 8
            && (clean(b.innerText).includes('下一页')
                || ['>', '›', '»', 'next', 'Next'].includes(clean(b.innerText))));
      }
      if (!nextBtn || nextBtn.classList.contains('disabled') || nextBtn.disabled) break;
      nextBtn.click();
      await new Promise(r => setTimeout(r, 800));
      const pageRows = [];
      for (const s of sels) {
        const els = [...document.querySelectorAll(s)].filter(e => visible(e) && clean(e.innerText));
        if (els.length) {
          els.forEach(e => pageRows.push(clean(e.innerText)));
          break;
        }
      }
      if (pageRows.length === 0) break;
      if (prevFirst !== null && clean(pageRows[0]) === clean(prevFirst)) break;
      prevFirst = pageRows[0];
      allRows = allRows.concat(pageRows);
      if (allRows.length >= totalCount) break;
      const activePager = document.querySelector('.el-pager li.active, .el-pager li.is-active');
      if (activePager) {
        const cur = parseInt(clean(activePager.innerText));
        const totalPages = Math.ceil(totalCount / pageSize);
        if (cur >= totalPages) break;
      }
    }
    rows = allRows;
  }

  const hasTable = !!document.querySelector(
    '.el-table, .ant-table, .ivu-table, table, [class*="table"]');
  return { rows, mode, hasTable, totalCount,
           hasRefreshBtn: !!refreshBtn, refreshOn, refreshClicked,
           refreshBtnClass: refreshCls, setupDone, sizeLabel,
           title: document.title, url: location.href };
}
"""


class Monitor(threading.Thread):
    def __init__(self, app):
        super().__init__(daemon=True)
        self.app = app
        self.cmd_q = queue.Queue()
        self.paused = False
        self.status = '启动中'
        self.status_ok = None
        self.last_alarm = 0.0
        self.fail_count = 0
        self.baseline_done = False
        self.baseline_count = 0
        self.alarming = False
        self.alarm_round = 0
        self.login_prompted = False
        self._ctx = None
        self._page = None
        self._pw = None
        self._refresh_click_attempts = 0
        self.state = load_state()
        self.seen = set(self.state.get('seen', []))
        self.last_count = 0
        self.last_change_time = time.time()

    def cmd(self, name):
        self.cmd_q.put(name)

    def _close_ctx(self):
        try:
            if self._ctx:
                self._ctx.close()
        except Exception:
            pass
        self._ctx = None
        self._page = None

    def _launch(self, headless):
        self._close_ctx()
        self._ctx = self._pw.chromium.launch_persistent_context(
            PROFILE_DIR, channel='msedge', headless=headless,
            viewport={'width': 1400, 'height': 900},
            args=['--disable-blink-features=AutomationControlled'])
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()

    def _minimize_window(self):
        """把监控用的 Edge 窗口最小化到后台（任务栏），不关闭。

        用 CDP 精准定位本页面所属窗口，避免误最小化用户的其它同名/相似标题窗口。
        失败只记录日志，不再退回可能误伤其它窗口的 EnumWindows 方案。
        """
        try:
            if not self._page or self._page.is_closed():
                return
            session = self._page.context.new_cdp_session(self._page)
            try:
                win = session.send('Browser.getWindowForTarget')
                session.send('Browser.setWindowBounds',
                             {'windowId': win['windowId'], 'bounds': {'windowState': 'minimized'}})
            finally:
                session.detach()
        except Exception as e:
            log.error('最小化窗口失败(可忽略): %s', e)

    def _goto(self, cfg):
        timeout = cfg['page_load_timeout_seconds'] * 1000
        self._page.goto(cfg['url'], timeout=timeout, wait_until='domcontentloaded')
        try:
            self._page.wait_for_load_state('networkidle', timeout=20000)
        except Exception:
            pass
        time.sleep(2)

    def _extract(self, cfg):
        refresh_text = cfg.get('auto_refresh_text') or '自动刷新'
        # 「自动刷新」是开关型控件：最多尝试 3 次 JS 点击（不滚动页面），
        # 点击后按钮 class 变色/加 active 即视为已开启，之后不再打扰页面
        attempts = getattr(self, '_refresh_click_attempts', 0)
        should_click = (cfg.get('auto_click_refresh', True)
                        and not (cfg.get('row_selector') or '')
                        and attempts < 3)
        res = self._page.evaluate(EXTRACT_JS, {
            'sel': cfg.get('row_selector') or '',
            'refreshText': refresh_text,
            'shouldClickRefresh': should_click,
            'pageSize': cfg.get('page_size', 100),
        })
        if res.get('refreshOn'):
            if attempts < 3:
                log.info('「自动刷新」已开启 (按钮样式: %s)', res.get('refreshBtnClass'))
            self._refresh_click_attempts = 99
        elif res.get('refreshClicked'):
            self._refresh_click_attempts = attempts + 1
            log.info('已点击「自动刷新」(第 %d 次)，点击后样式: %s',
                     self._refresh_click_attempts, res.get('refreshBtnClass'))
        return res

    def _is_login_page(self, cfg, url):
        u = (url or '').lower()
        target_host = 'dcops.idc.tencent.com'
        if target_host not in u:
            return True
        return any(k in u for k in cfg['login_url_keywords'])

    def _fail(self, cfg, reason, detail=''):
        self.fail_count += 1
        self.status = f'异常: {reason}'
        self.status_ok = False
        self.app.refresh()
        log.warning('自检失败(%s次): %s %s', self.fail_count, reason, detail)
        now = time.time()
        if now - self.last_alarm >= cfg['alarm_cooldown_seconds']:
            self.last_alarm = now
            if self.fail_count <= 1:
                sound_key = 'alarm_sound'
            elif self.fail_count == 2:
                sound_key = 'second_alarm_sound'
            else:
                sound_key = 'third_alarm_sound'
            play_sound(cfg.get(sound_key, cfg['alarm_sound']))
            toast('⚠️ DCOPS 监控异常', f'{reason}，请检查！({time.strftime("%H:%M:%S")})')

    def _ok(self, n_rows):
        if self.status_ok is False:
            toast('✅ DCOPS 监控已恢复', f'页面监听恢复正常，当前待办 {n_rows} 条')
        self.fail_count = 0
        self.status = f'正常 | 待办 {n_rows} 条 | {time.strftime("%H:%M:%S")}'
        self.status_ok = True
        self.app.refresh()

    def _ack_alarm(self):
        """用户点击「确认新工单」：停止持续告警，将基线更新为当前待办数。"""
        if not self.alarming:
            return
        self.alarming = False
        self.alarm_round = 0
        old_base = self.baseline_count
        self.baseline_count = self.last_count
        log.info('用户确认新工单，基线 %d → %d', old_base, self.baseline_count)
        self.status = f'正常 | 待办 {self.last_count} 条 | 已确认 | {time.strftime("%H:%M:%S")}'
        self.app.refresh()
        toast('DCOPS 监控', f'已确认，基线更新为 {self.baseline_count} 条')

    def _login_flow(self, cfg):
        log.info('打开登录窗口，等待用户登录…')
        toast('DCOPS 监控', '请在弹出的 Edge 窗口中完成登录，登录后窗口会转入后台')
        try:
            if not self._ctx or not self._page or self._page.is_closed():
                self._launch(headless=False)
            self._goto(cfg)
            deadline = time.time() + 600
            renavigated = False
            while time.time() < deadline:
                if self._page.is_closed():
                    self._launch(headless=False)
                    self._goto(cfg)
                try:
                    res = self._extract(cfg)
                    if not self._is_login_page(cfg, res.get('url') or self._page.url):
                        if res.get('hasTable'):
                            toast('DCOPS 监控', '登录成功，转入后台监控')
                            log.info('登录成功')
                            break
                        elif not renavigated:
                            renavigated = True
                            self._goto(cfg)
                except Exception:
                    pass
                time.sleep(2)
        finally:
            if cfg.get('minimize_window') and not cfg.get('headless', False):
                self._minimize_window()
            self.login_prompted = False

    def _snapshot(self):
        try:
            os.makedirs(DEBUG_DIR, exist_ok=True)
            ts = time.strftime('%Y%m%d_%H%M%S')
            if self._page:
                self._page.screenshot(path=os.path.join(DEBUG_DIR, f'page_{ts}.png'), full_page=True)
                with open(os.path.join(DEBUG_DIR, f'page_{ts}.html'), 'w', encoding='utf-8') as f:
                    f.write(self._page.content())
                toast('DCOPS 监控', '页面快照已保存到 debug 目录')
        except Exception as e:
            log.error('导出快照失败: %s', e)

    def _poll(self, cfg):
        try:
            fresh = False
            need_navigate = False
            if not self._ctx or not self._page or self._page.is_closed():
                self._launch(headless=cfg.get('headless', False))
                fresh = True
                need_navigate = True
            elif self.fail_count > 0:
                need_navigate = True
            elif time.time() - self.last_change_time > 1800:
                need_navigate = True
                log.info('待办30分钟无变化，刷新页面')
            if need_navigate:
                self._goto(cfg)

            res = self._extract(cfg)
            final_url = res.get('url') or self._page.url
            if self._is_login_page(cfg, final_url):
                self._fail(cfg, '登录已失效', final_url)
                if not self.login_prompted:
                    self.login_prompted = True
                    self._login_flow(cfg)
                return
            if not res.get('hasTable'):
                self._fail(cfg, '页面上找不到待办列表', res.get('url', ''))
                return

            if not res.get('hasRefreshBtn', False) and not getattr(self, '_btn_missing_logged', False):
                self._btn_missing_logged = True
                log.warning('页面上未找到「%s」按钮，网页可能已改版；'
                            '可修改 config.json 中 auto_refresh_text 适配', (cfg.get('auto_refresh_text') or '自动刷新'))

            # 基线门槛：每页条数还没切换成功时不建立基线、不做告警判断，
            # 否则会把"切条数前看到的 10 条"当成基线，切到 100 条后误报新工单
            if not self.baseline_done and not res.get('setupDone', True):
                self.status = '初始化中: 切换每页100条…'
                self.app.refresh()
                log.info('等待每页条数切换为 %s 后建立基线 (当前: %s)',
                         cfg.get('page_size', 100), res.get('sizeLabel') or '未知')
                return

            if fresh and cfg.get('minimize_window') and not cfg.get('headless', False):
                self._minimize_window()

            rows = [r for r in res['rows'] if not any(k in r for k in cfg['ignore_row_keywords'])]
            count = len(rows)

            # 防改版保护：分页显示有数据但行选择器一条都没匹配到时，
            # 视为读取失败而不是待办清零，避免基线被错误下调造成误报
            if count == 0 and res.get('totalCount', 0) > 0:
                self._fail(cfg, '页面有数据但未读取到列表行(疑似改版)',
                           f"mode={res.get('mode')} total={res.get('totalCount')} url={res.get('url', '')}")
                return

            hashes = {hashlib.sha1(r.encode('utf-8')).hexdigest(): r for r in rows}

            if not self.baseline_done:
                self.baseline_done = True
                self.seen = set(hashes.keys())
                self._save_seen()
                self.baseline_count = count
                self.alarming = False
                log.info('基线建立: %s 条待办 (mode=%s)', count, res.get('mode'))
                toast('DCOPS 监控已启动', f'当前待办 {count} 条，出现新工单会立即提醒')
                self.last_change_time = time.time()
            else:
                new_hashes = [h for h in hashes if h not in self.seen]

                if count > self.baseline_count:
                    if not self.alarming:
                        self.alarming = True
                        self.alarm_round = 0
                        log.info('待办超基线: 基线 %d → 当前 %d，进入持续告警', self.baseline_count, count)
                    self.alarm_round += 1
                    if self.alarm_round == 1:
                        sound_key = 'new_ticket_sound'
                    elif self.alarm_round == 2:
                        sound_key = 'new_ticket2_sound'
                    else:
                        sound_key = 'confirm_ticket_sound'
                    play_sound(cfg.get(sound_key, cfg['new_ticket_sound']))
                    diff = count - self.baseline_count
                    toast(f'🆕 DCOPS 新工单 (+{diff})',
                          f'待办 {self.baseline_count} → {count}，右键托盘「确认新工单」可停止提醒')
                elif count == self.baseline_count and new_hashes and count > 0:
                    log.info('待办数量不变(%d)但检测到 %d 条新工单内容', count, len(new_hashes))
                    play_sound(cfg['new_ticket_sound'])
                    toast('🆕 DCOPS 新工单', f'待办 {count} 条（有新工单进入），请查看')
                    self.seen.update(hashes.keys())
                    self._save_seen()
                    self.last_change_time = time.time()
                    self.last_count = count
                    self._ok(count)
                    return
                elif count < self.baseline_count:
                    old_base = self.baseline_count
                    self.baseline_count = count
                    if self.alarming:
                        self.alarming = False
                        self.alarm_round = 0
                        log.info('待办回落到基线 %d→%d，告警解除', old_base, count)
                    else:
                        log.info('待办减少，基线下调 %d → %d', old_base, count)
                elif count == self.baseline_count and self.alarming:
                    self.alarming = False
                    self.alarm_round = 0
                    log.info('待办回到基线 %d，告警解除', count)

                if count != self.last_count or new_hashes:
                    self.last_change_time = time.time()
                self.seen.update(hashes.keys())
                self._save_seen()
            self.last_count = count
            self._ok(count)
        except Exception as e:
            log.error('轮询异常: %s', e)
            try:
                if self._page and not self._page.is_closed() and self._ctx is not None:
                    pass
                else:
                    self._ctx = None
                    self._page = None
            except Exception:
                self._ctx = None
                self._page = None
            self._fail(cfg, '无法访问监控页面', str(e)[:200])

    def _save_seen(self):
        lst = list(self.seen)
        if len(lst) > 3000:
            lst = lst[-3000:]
            self.seen = set(lst)
        save_state({'seen': lst})

    def run(self):
        try:
            from playwright.sync_api import sync_playwright
            pw_ctx = sync_playwright()
        except Exception as e:
            import traceback
            self.status = '异常: 浏览器引擎启动失败'
            self.status_ok = False
            self.app.refresh()
            fatal_report('浏览器引擎启动失败',
                         f'{e}\n\n{traceback.format_exc()}\n\n'
                         '请确认完整拷贝了整个 DCOPSMonitor 文件夹（含 _internal），并检查杀毒软件是否拦截了内置的 node.exe。')
            return
        with pw_ctx as pw:
            self._pw = pw
            next_poll = 0
            while True:
                try:
                    c = self.cmd_q.get(timeout=0.5)
                except queue.Empty:
                    c = None
                if c == 'quit':
                    self._close_ctx()
                    return
                if c == 'pause':
                    self.paused = not self.paused
                    self.status = '已暂停' if self.paused else '恢复中…'
                    self.status_ok = None if self.paused else self.status_ok
                    self.app.refresh()
                    if not self.paused:
                        next_poll = 0
                elif c == 'check_now':
                    next_poll = 0
                elif c == 'login':
                    self._login_flow(load_config())
                    next_poll = 0
                elif c == 'snapshot':
                    self._snapshot()
                elif c == 'ack':
                    self._ack_alarm()

                if self.paused:
                    continue

                if time.time() >= next_poll:
                    cfg = load_config()
                    self._poll(cfg)
                    next_poll = time.time() + cfg['poll_interval_seconds']


class App:
    def __init__(self):
        self.monitor = Monitor(self)
        self.icon = None

    def _make_image(self, color):
        from PIL import Image, ImageDraw
        img = Image.new('RGBA', (64, 64), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        d.ellipse([*(4, 4, 60, 60)], fill=color)
        d.text((22, 14), 'D', fill='white', font_size=36)
        return img

    def _color(self):
        if self.monitor.paused:
            return (128, 128, 128, 255)
        if self.monitor.status_ok is True:
            return (32, 160, 64, 255)
        if self.monitor.status_ok is False:
            return (220, 48, 48, 255)
        return (64, 120, 220, 255)

    def refresh(self):
        if self.icon:
            try:
                self.icon.icon = self._make_image(self._color())
                self.icon.title = f'DCOPS工单监控 - {self.monitor.status}'[:120]
                self.icon.update_menu()
            except Exception:
                pass

    def run(self):
        import pystray
        from pystray import Menu, MenuItem as MI

        m = self.monitor

        def status_text(_):
            return f'状态: {m.status}'[:60]

        def pause_text(_):
            return '恢复监控' if m.paused else '暂停监控'

        def ack_text(_):
            diff = (m.last_count - m.baseline_count) if m.alarming else 0
            return f'✅ 确认新工单 (+{diff})' if m.alarming else '✅ 确认新工单'

        def ack_enabled(_):
            return m.alarming

        cfg0 = load_config()
        menu = Menu(
            MI(status_text, None, enabled=False),
            Menu.SEPARATOR,
            MI(ack_text, lambda: m.cmd('ack'), default=True, enabled=ack_enabled),
            MI(pause_text, lambda: m.cmd('pause')),
            MI('立即检查一次', lambda: m.cmd('check_now')),
            MI('登录 / 修复登录', lambda: m.cmd('login')),
            Menu.SEPARATOR,
            MI('测试: 新工单提示音(第1轮)', lambda: play_sound(load_config()['new_ticket_sound'])),
            MI('测试: 新工单提示音(第2轮)', lambda: play_sound(load_config().get('new_ticket2_sound', 'sounds/new_ticket2.mp3'))),
            MI('测试: 确认提示音(第3轮+)', lambda: play_sound(load_config().get('confirm_ticket_sound', 'sounds/confirm_ticket.mp3'))),
            MI('测试: 故障告警音(第1次)', lambda: play_sound(load_config()['alarm_sound'])),
            MI('测试: 故障告警音(第2次)', lambda: play_sound(load_config().get('second_alarm_sound', 'sounds/second_alarm.mp3'))),
            MI('测试: 故障告警音(第3次+)', lambda: play_sound(load_config().get('third_alarm_sound', 'sounds/third_alarm.mp3'))),
            MI('测试: 系统通知', lambda: toast('DCOPS 监控', '这是一条测试通知')),
            Menu.SEPARATOR,
            MI('打开监控页面', lambda: webbrowser.open(load_config()['url'])),
            MI('打开配置文件', lambda: os.startfile(CONFIG_PATH)),
            MI('打开日志', lambda: os.startfile(LOG_PATH)),
            MI('导出页面快照(调试)', lambda: m.cmd('snapshot')),
            Menu.SEPARATOR,
            MI('退出', self.quit),
        )

        self.icon = pystray.Icon('dcops_monitor', self._make_image(self._color()),
                                 'DCOPS工单监控 - 启动中', menu)
        m.start()
        self.icon.run()

    def quit(self):
        self.monitor.cmd('quit')
        time.sleep(1)
        _toast_cleanup()
        self.icon.stop()


def single_instance():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(('127.0.0.1', 48765))
        return s
    except OSError:
        toast('DCOPS 监控', '程序已在运行中（任务栏托盘图标）')
        sys.exit(0)


if __name__ == '__main__':
    setup_logging()
    try:
        import platform
        log.info('环境: python=%s os=%s frozen=%s console=%s',
                 platform.python_version(), platform.platform(),
                 getattr(sys, 'frozen', False), _HAS_CONSOLE)
        log.info('BASE_DIR=%s', BASE_DIR)
    except Exception:
        pass

    try:
        err = preflight_check()
        if err:
            fatal_report(err[0], err[1])
            sys.exit(1)

        _lock = single_instance()
        save_default_config_if_missing()
        log.info('========== DCOPS 工单监控启动 ==========')
        if _HAS_CONSOLE:
            sys.stderr.write(f'DCOPS Monitor 启动中...\n  BASE_DIR={BASE_DIR}'
                             f'\n  config.json 存在={os.path.exists(CONFIG_PATH)}'
                             f'\n  sounds 目录存在={os.path.isdir(os.path.join(BASE_DIR, "sounds"))}\n')
            sys.stderr.flush()
        App().run()
    except SystemExit:
        raise
    except BaseException:
        import traceback
        tb = traceback.format_exc()
        try:
            with open(os.path.join(BASE_DIR, 'crash.txt'), 'w', encoding='utf-8') as f:
                f.write(tb)
        except Exception:
            pass
        log.error('未捕获异常:\n%s', tb)
        if _HAS_CONSOLE:
            try:
                sys.stderr.write('\n' + tb + '\n')
                sys.stderr.write('\n程序启动失败，请把以上错误信息截图发给我，然后按回车键退出...')
                sys.stderr.flush()
                input()
            except Exception:
                pass
            os._exit(1)
        else:
            fatal_report('DCOPS 监控运行异常退出', tb)
            _toast_cleanup()
            os._exit(1)
