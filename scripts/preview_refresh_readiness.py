"""Freeze time before mounting the purge UI so its automatic polling cannot overtake manual input."""

from pathlib import Path

path = Path("frontend/tests/test_backtest_purge_browser.py")
source = path.read_text(encoding="utf-8")
start = source.index("def test_keyboard_refresh_moves_focus_to_failed_retry")
selected = source[start:]
before = """        page.clock.install()
        page.goto(origin + DETAIL)"""
after = """        page.clock.install()
        page.clock.pause_at(page.evaluate("Date.now()") + 100)
        page.goto(origin + DETAIL)"""
assert selected.count(before) == 2
assert selected.count('        page.clock.pause_at(page.evaluate("Date.now()") + 500)\n') == 2
selected = selected.replace(before, after)
selected = selected.replace('        page.clock.pause_at(page.evaluate("Date.now()") + 500)\n', "")
path.write_text(source[:start] + selected, encoding="utf-8")
