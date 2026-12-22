"""诊断脚本：网页改版后跑这个，看选择器还命不命中。

用法：
    python diagnose.py            # 使用 DCOPSMonitor 目录的 edge-profile（复用已登录状态）
    python diagnose.py --fresh    # 全新登录（会打开窗口让你登录）

输出：
- 页面标题 / URL / 是否登录页
- 表格行选择器命中数量与样例
- 「自动刷新」按钮是否找到（按钮全文列出，方便找新文案）
- 分页总数 / 每页条数 / 下一页按钮命中情况
- 截图 + HTML 保存到 debug 目录
"""
import argparse
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import importlib.util
spec = importlib.util.spec_from_file_location('main', os.path.join(HERE, 'main.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fresh', action='store_true', help='使用全新的浏览器配置目录（重新登录）')
    ap.add_argument('--profile', default=None, help='指定 edge-profile 目录')
    args = ap.parse_args()

    cfg = m.load_config()
    profile = args.profile or m.PROFILE_DIR
    if args.fresh:
        profile = os.path.join(m.BASE_DIR, 'edge-profile-fresh')

    edge = m.find_edge()
    if not edge:
        print('未找到 Microsoft Edge')
        sys.exit(1)

    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            profile, channel='msedge', headless=False,
            viewport={'width': 1400, 'height': 900})
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto(cfg['url'], timeout=cfg['page_load_timeout_seconds'] * 1000,
                  wait_until='domcontentloaded')
        try:
            page.wait_for_load_state('networkidle', timeout=20000)
        except Exception:
            pass
        time.sleep(2)

        res = page.evaluate(m.EXTRACT_JS, {
            'sel': cfg.get('row_selector') or '',
            'refreshText': cfg.get('auto_refresh_text') or '自动刷新',
        })

        url = res.get('url') or page.url
        print('==== 诊断结果 ====')
        print('标题      :', res.get('title'))
        print('URL       :', url)
        print('登录页?   :', m.Monitor._is_login_page(m.Monitor.__new__(m.Monitor), cfg, url))
        print('表格存在  :', res.get('hasTable'))
        print('行选择器  :', res.get('mode'))
        print('行数      :', len(res.get('rows') or []))
        print('分页总数  :', res.get('totalCount'))
        print('刷新按钮  :', '找到' if res.get('hasRefreshBtn') else '未找到！')

        if not res.get('hasRefreshBtn'):
            print('\n页面上的按钮文本（供核对按钮文案）:')
            btns = page.evaluate("""
              () => [...document.querySelectorAll('button, .el-button, [role=button], a')]
                .filter(e => e.offsetWidth || e.offsetHeight)
                .map(e => e.innerText.replace(/\\s+/g, ' ').trim())
                .filter(t => t && t.length < 20)
            """)
            seen = []
            for t in btns:
                if t not in seen:
                    seen.append(t)
            for t in seen[:40]:
                print('   -', repr(t))

        os.makedirs(m.DEBUG_DIR, exist_ok=True)
        ts = time.strftime('%Y%m%d_%H%M%S')
        png = os.path.join(m.DEBUG_DIR, f'diag_{ts}.png')
        html = os.path.join(m.DEBUG_DIR, f'diag_{ts}.html')
        page.screenshot(path=png, full_page=True)
        with open(html, 'w', encoding='utf-8') as f:
            f.write(page.content())
        print('\n截图:', png)
        print('HTML:', html)
        print('（按回车关闭浏览器）')
        try:
            input()
        except Exception:
            pass
        ctx.close()


if __name__ == '__main__':
    main()
