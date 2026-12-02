"""Wait for the browser to finish its initial refresh before pausing its clock."""

from pathlib import Path


path = Path("frontend/tests/test_backtest_purge_browser.py")
source = path.read_text(encoding="utf-8")
first = """        expect(refresh).to_be_visible()
        page.clock.pause_at"""
ready = """        expect(refresh).to_be_visible()
        expect(refresh).not_to_have_class(re.compile(r"\bant-btn-loading\b"))
        page.clock.pause_at"""
assert source.count(first) == 1
source = source.replace(first, ready)
second = """        expect(task_link).to_be_visible()
        page.clock.pause_at"""
ready = """        expect(task_link).to_be_visible()
        refresh = page.get_by_role("button", name="刷新状态")
        expect(refresh).not_to_have_class(re.compile(r"\bant-btn-loading\b"))
        page.clock.pause_at"""
assert source.count(second) == 1
path.write_text(source.replace(second, ready), encoding="utf-8")
