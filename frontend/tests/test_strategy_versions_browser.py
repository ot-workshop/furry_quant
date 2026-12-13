"""Real browser and worker exercise for strategy versions, accounts, and deep links."""

import os
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tests" / "integration")]

from test_formula_library_browser import queued  # noqa: E402
from test_formula_library_postgres import ready  # noqa: E402
from test_forward_registration_browser import browser as browser  # noqa: E402
from test_forward_registration_browser import screen, serve  # noqa: E402
from test_mixed_research_postgres import mixed as mixed  # noqa: E402
from test_mixed_research_postgres import submit  # noqa: E402
from test_postgres_runtime import engine as engine  # noqa: E402
from test_strategy_versions_postgres import URL, dynamic, path  # noqa: E402

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL")


def save(page, label):
    with page.expect_response(lambda reply: reply.request.method == "POST" and reply.url.endswith(URL)) as reply:
        page.get_by_role("button", name=label).click()
    assert reply.value.status == 201, reply.value.text()
    return reply.value.json()


def test_strategy_editor_versions_and_qlib_links(engine, mixed, tmp_path, browser):
    client, queue, store, execute, _, source, request = mixed
    factor = dynamic(request, source)
    base = execute(ready(submit(client, request, "original-research"), 202)["id"])
    assert base["status"] == "succeeded", base["error"]
    with (
        serve(engine, tmp_path, data_root=tmp_path / "data") as origin,
        browser.new_context(viewport={"width": 1440, "height": 980}, reduced_motion="reduce") as context,
    ):
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(8000)
        page.goto(origin + "/research/new?from=" + base["id"])
        page.get_by_label("研究名称").fill("开盘动量与趋势")
        saved = save(page, "保存为策略")
        assert queue.list()["total"] == 1
        root = origin + "/strategies/" + saved["id"]
        expect(page).to_have_url(root + "/1")
        expect(page.get_by_role("button", name="提交策略回测")).to_be_enabled()
        stored = ready(client.get(path(saved)))["request"]
        assert stored["allocation"]["limits"][factor] == base["request"]["allocation"]["limits"][factor]
        assert stored["factors"][1]["saved_formula"]["formula_id"] == source["formula_id"]
        assert stored["backtest"] == base["request"]["backtest"]
        screen(page, "strategy-v1")
        page.get_by_role("button", name="编辑为新版本").click()
        page.get_by_label("研究名称").fill("开盘动量与趋势 · 双持仓")
        page.get_by_label("目标持股数量").fill("2")
        page.get_by_label("目标持股数量").blur()
        second = save(page, "保存新版本")
        assert second["revision"] == 2 and second["id"] == saved["id"]
        expect(page).to_have_url(root + "/2")
        assert ready(client.get(path(second)))["request"]["backtest"]["topk"] == 2
        assert ready(client.get(path(saved)))["request"] == stored
        page.reload()
        page.get_by_role("combobox", name="策略版本").click()
        page.locator(".ant-select-dropdown:visible").get_by_text("第 1 版", exact=True).click()
        expect(page).to_have_url(root + "/1")
        expect(page.get_by_role("button", name="编辑为新版本")).to_have_count(0)
        end = page.get_by_label("回测结束日期", exact=True)
        end.click()
        end.fill("2025-03-21")
        end.press("Enter")
        page.get_by_text("运行此版本", exact=True).click()
        expect(end).to_have_value("2025-03-21")
        task_id = queued(page, page.get_by_role("button", name="提交策略回测").click, path(saved) + "/runs")
        account = execute(task_id)
        assert account["status"] == "succeeded", account["error"]
        assert account["request"]["backtest"] == {**stored["backtest"], "end": "2025-03-21"}
        assert account["request"]["factors"] == stored["factors"]
        page.goto(origin + "/tasks?focus=" + task_id)
        page.get_by_role("link", name="查看策略 · 第 1 版").first.click()
        expect(page).to_have_url(root + "/1")
        expect(page.get_by_role("link", name="查看回测", exact=True)).to_have_attribute(
            "href", "/backtests/" + account["result"]["backtest_run_id"]
        )
        compare = queued(page, page.get_by_role("button", name="固定与动态权重对照").click, path(saved) + "/runs")
        result = execute(compare)
        assert result["status"] == "succeeded", result["error"]
        eid = result["result"]["experiment_run_id"]
        rows = store.get("experiments", eid)["rows"]
        assert len({r["backtest_run_id"] for r in rows}) == 2
        page.goto(root + "/1")
        screen_link = page.get_by_role("link", name="查看比较", exact=True)
        expect(screen_link).to_have_attribute("href", "/experiments/" + eid)
        screen(page, "strategy-runs")
        screen_link.click()
        expect(page.get_by_text("策略净值", exact=True)).to_be_visible()
        for row in rows:
            expect(page.locator(f'a[href^="/backtests/{row["backtest_run_id"]}"]').first).to_be_visible()
        page.goto(root + "/1")
        page.get_by_role("button", name="复制策略").click()
        page.get_by_label("副本名称").fill("独立研究副本")
        copied = save(page, "创建副本")
        assert copied["id"] != saved["id"] and copied["revision"] == 1
        expect(page).to_have_url(origin + "/strategies/" + copied["id"] + "/1")
        page.get_by_role("link", name="返回策略库").click()
        expect(page.get_by_role("link", name=second["name"], exact=True)).to_be_visible()
        expect(page.get_by_role("link", name=copied["name"], exact=True)).to_be_visible()
        screen(page, "strategy-library", full_page=False)
        page.set_viewport_size({"width": 390, "height": 900})
        page.get_by_text(second["name"], exact=True).first.click()
        expect(page).to_have_url(root + "/2")
        expect(page.get_by_text("此版本还没有运行记录")).to_be_visible()
        for width in (390, 320):
            page.set_viewport_size({"width": width, "height": 900})
            expect(page.get_by_role("button", name="提交策略回测")).to_be_enabled()
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth+1")
            screen(page, "strategy-mobile-" + str(width))
        assert not errors
