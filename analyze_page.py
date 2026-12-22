"""页面深度分析：抓取 DCOPS 待办页源码，定位「自动刷新」控件与分页结构。

用法（需先退出正在运行的 DCOPSMonitor 托盘程序，避免 profile 锁冲突）：
    python analyze_page.py

输出（保存到 debug/ 目录）：
- page_时间戳.html   完整页面源码
- page_时间戳.png    整页截图
- analysis.txt       分析报告（自动刷新控件 outerHTML、分页/条数区域 outerHTML、表格结构）
"""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import importlib.util
spec = importlib.util.spec_from_file_location('main', os.path.join(HERE, 'main.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

ANALYZE_JS = """
() => {
  const clean = t => (t || '').replace(/\\s+/g, ' ').trim();
  const visible = e => !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
  const out = { refreshCandidates: [], sizeInfo: null, pagination: null,
                tableInfo: null, switchLike: [] };

  // 1) 找所有文本含「自动刷新」的可见元素及其祖先链
  const all = [...document.querySelectorAll('*')].filter(visible);
  for (const el of all) {
    const t = clean(el.innerText || '');
    if (!t || t.length > 30) continue;
    if (t.includes('自动刷新')) {
      // 记录自身与两级祖先，判断哪个才是真正的控件
      const chain = [];
      let cur = el;
      for (let i = 0; i < 3 && cur; i++) {
        chain.push({
          tag: cur.tagName,
          cls: cur.className && cur.className.toString ? cur.className.toString() : '',
          outer: cur.outerHTML.slice(0, 800),
        });
        cur = cur.parentElement;
      }
      out.refreshCandidates.push({ text: t, chain });
      if (out.refreshCandidates.length >= 5) break;
    }
  }

  // 2) 分页区域（总数 + 条数选择器）
  const pg = document.querySelector('.el-pagination');
  if (pg) out.pagination = { cls: pg.className.toString(), outer: pg.outerHTML.slice(0, 2500) };
  const sizeEl = document.querySelector('.el-pagination__sizes');
  if (sizeEl) out.sizeInfo = { outer: sizeEl.outerHTML.slice(0, 1500) };

  // 3) 表格行结构（第一条 outerHTML + 行数）
  const sels = ['.el-table__body-wrapper table tbody tr', '.el-table__row',
                '.ant-table-tbody > tr', '[class*="table"] tbody tr', 'table tbody tr'];
  for (const s of sels) {
    const els = [...document.querySelectorAll(s)].filter(visible);
    if (els.length) {
      out.tableInfo = { selector: s, count: els.length,
                        firstRow: els[0].outerHTML.slice(0, 1200) };
      break;
    }
  }

  // 4) 页面上所有 switch/checkbox 类控件（自动刷新常做成开关）
  for (const el of all) {
    const cls = (el.className && el.className.toString) ? el.className.toString() : '';
    if (/switch|checkbox|toggle/i.test(cls) || el.getAttribute('role') === 'switch') {
      out.switchLike.push({
        cls, role: el.getAttribute('role'),
        checked: el.getAttribute('aria-checked'),
        outer: el.outerHTML.slice(0, 500),
      });
      if (out.switchLike.length >= 10) break;
    }
  }
  return out;
}
"""


def main():
    cfg = m.load_config()
    edge = m.find_edge()
    if not edge:
        print('未找到 Microsoft Edge')
        sys.exit(1)

    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        try:
            ctx = p.chromium.launch_persistent_context(
                m.PROFILE_DIR, channel='msedge', headless=True,
                viewport={'width': 1400, 'height': 900})
        except Exception as e:
            print('打开浏览器失败（profile 可能被正在运行的监控占用）：', e)
            print('请先退出 DCOPSMonitor 托盘程序（右键托盘图标 -> 退出），再运行本脚本')
            sys.exit(2)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        print('打开页面:', cfg['url'])
        page.goto(cfg['url'], timeout=cfg['page_load_timeout_seconds'] * 1000,
                  wait_until='domcontentloaded')
        try:
            page.wait_for_load_state('networkidle', timeout=20000)
        except Exception:
            pass
        time.sleep(3)

        url = page.url
        print('最终 URL:', url)
        if m.Monitor._is_login_page(m.Monitor.__new__(m.Monitor), cfg, url):
            print('!! 当前是登录页 —— profile 登录态失效，请在打开的窗口里手动登录后重跑')
            ctx.close()
            sys.exit(3)

        os.makedirs(m.DEBUG_DIR, exist_ok=True)
        ts = time.strftime('%Y%m%d_%H%M%S')
        html_path = os.path.join(m.DEBUG_DIR, f'page_{ts}.html')
        with open(html_path, 'w', encoding='utf-8') as f:
            f.write(page.content())

        res = page.evaluate(ANALYZE_JS)
        png_path = os.path.join(m.DEBUG_DIR, f'page_{ts}.png')
        page.screenshot(path=png_path, full_page=True)

        lines = []
        lines.append(f'URL: {url}')
        lines.append(f'标题: {page.title()}')
        lines.append('')
        lines.append('==== 自动刷新控件候选（自身+两级祖先）====')
        for c in res.get('refreshCandidates', []):
            lines.append(f'--- text={c["text"]!r}')
            for node in c['chain']:
                lines.append(f'  <{node["tag"]} class="{node["cls"]}">')
                lines.append(f'    {node["outer"][:400]}')
        lines.append('')
        lines.append('==== switch/checkbox 类控件 ====')
        for s in res.get('switchLike', []):
            lines.append(f'  cls={s["cls"]} aria-checked={s["checked"]}')
            lines.append(f'    {s["outer"][:300]}')
        lines.append('')
        lines.append('==== 分页区域 ====')
        if res.get('pagination'):
            lines.append(f'  cls={res["pagination"]["cls"]}')
            lines.append(f'  {res["pagination"]["outer"][:2000]}')
        if res.get('sizeInfo'):
            lines.append(f'  sizes: {res["sizeInfo"]["outer"][:1200]}')
        lines.append('')
        lines.append('==== 表格 ====')
        if res.get('tableInfo'):
            ti = res['tableInfo']
            lines.append(f"  选择器: {ti['selector']}  行数: {ti['count']}")
            lines.append(f"  首行: {ti['firstRow'][:800]}")
        report = '\n'.join(lines)
        rpt_path = os.path.join(m.DEBUG_DIR, f'analysis_{ts}.txt')
        with open(rpt_path, 'w', encoding='utf-8') as f:
            f.write(report)
        print(report[:3000])
        print('\n完整报告:', rpt_path)
        print('页面源码:', html_path)
        print('截图    :', png_path)
        ctx.close()


if __name__ == '__main__':
    main()
