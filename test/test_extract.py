"""测试修复后的采集逻辑（镜像真实 DCOPS 页面 DOM 结构）：

1. 新旧两种页面布局都能正确采集（开启自动刷新 -> 100条/页 -> 翻页累加）
2. 每页条数读取走纯 DOM（selected 项 / input.value），切换幂等（已 100 不再点击）
3. 「自动刷新」按钮：JS 点击开启一次 -> 按钮变色 -> 后续轮询检测到已开启不再点击
4. setupDone 状态正确（基线门槛）
"""
import sys, os, importlib.util

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, SRC)

spec = importlib.util.spec_from_file_location('m', os.path.join(SRC, 'main.py'))
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
EXTRACT_JS = m.EXTRACT_JS

from playwright.sync_api import sync_playwright

PARAMS = {'sel': '', 'refreshText': '自动刷新', 'shouldClickRefresh': True, 'pageSize': 100}


def run(page, path, label):
    page.goto('file:///' + path.replace('\\', '/'))
    res = page.evaluate(EXTRACT_JS, PARAMS)
    rows = res['rows']
    print(f'--- {label} ---')
    print(f"rows={len(rows)} totalCount={res['totalCount']} setupDone={res['setupDone']} "
          f"sizeLabel={res['sizeLabel']!r} refreshOn={res['refreshOn']} "
          f"refreshClicked={res['refreshClicked']}")
    assert res['hasRefreshBtn'], f'{label}: 未找到自动刷新按钮'
    assert res['refreshClicked'], f'{label}: 首轮应点击开启自动刷新'
    assert res['refreshOn'], f'{label}: 点击后应检测到已开启'
    assert res['setupDone'], f'{label}: 条数切换未完成'
    if res['sizeLabel']:
        assert '100' in res['sizeLabel'], f'{label}: 条数应为100, 实际 {res["sizeLabel"]!r}'
    assert len(rows) == 130, f'{label}: 应采集 130 行, 实际 {len(rows)}'

    # 第二轮：按钮已开启 -> 不再点击；条数已 100 -> 不再切换
    clicks0 = page.evaluate('window._refreshClicks || 0')
    size0 = page.evaluate('window._sizeClicks || 0')
    res2 = page.evaluate(EXTRACT_JS, PARAMS)
    clicks1 = page.evaluate('window._refreshClicks || 0')
    size1 = page.evaluate('window._sizeClicks || 0')
    assert clicks0 == clicks1 == 1, f'{label}: 刷新按钮只应点击1次, 实际 {clicks0}->{clicks1}'
    assert size0 == size1, f'{label}: 条数不应重复切换 ({size0}->{size1})'
    assert res2['refreshOn'], f'{label}: 第二轮应检测到已开启'
    assert res2['setupDone'], f'{label}: 第二轮 setupDone 应为 True'
    print(f'PASS {label} (刷新按钮点击 {clicks1} 次, 条数切换 {size1} 次, 均仅首次)\n')


with sync_playwright() as p:
    browser = p.chromium.launch(channel='msedge', headless=True)
    page = browser.new_page(viewport={'width': 1400, 'height': 900})
    run(page, os.path.join(SRC, 'test', 'old_layout.html'), '旧版 Element-UI 布局(镜像真实DOM)')
    run(page, os.path.join(SRC, 'test', 'new_layout.html'), '新版(改版后)布局')
    browser.close()
print('全部测试通过')
