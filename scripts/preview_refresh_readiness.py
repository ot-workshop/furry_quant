"""Run controlled diagnostics on the manual purge and forward submit interactions."""

from pathlib import Path


path = Path("frontend/tests/test_backtest_purge_browser.py")
source = path.read_text(encoding="utf-8")
start = source.index("def test_keyboard_refresh_moves_focus_to_failed_retry")
selected = source[start:]
clock = '        page.clock.install()\n'
manual_poll = '''        page.add_init_script("""
            (() => {
                const original = window.setInterval.bind(window);
                window.setInterval = (callback, delay, ...args) => {
                    if (delay === 2000) {
                        console.log("BROWSER suspend the purge polling interval");
                        return original(callback, 2147483647, ...args);
                    }
                    return original(callback, delay, ...args);
                };
            })()
        """)
'''
wait = '        page.clock.pause_at(page.evaluate("Date.now()") + 500)\n'
assert selected.count(clock) == selected.count(wait) == 2
selected = selected.replace(clock, manual_poll).replace(wait, "")
path.write_text(source[:start] + selected, encoding="utf-8")

path = Path("frontend/src/pages/ForwardRegistrationNewPage.tsx")
source = path.read_text(encoding="utf-8")
attribute = '                htmlType="submit"\n'
assert source.count(attribute) == 1
source = source.replace(
    attribute,
    attribute + '                aria-label={waiting ? "正在确认登记" : "确认登记"}\n',
)
path.write_text(source, encoding="utf-8")
