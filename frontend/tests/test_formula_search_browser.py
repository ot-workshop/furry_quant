"""Verify the synthetic search UI through HTTP, PostgreSQL and the actual task child."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect
from sqlalchemy import create_engine, text
from test_formula_library_browser import browser as browser
from test_formula_library_browser import button, fit, queued, screen, serve
from test_formula_search_postgres import FORMULAS, TASKS, drain, service

from finance_quant import server
from finance_quant.application.formula_search_sample import SAMPLE_ID, install_sample, snapshot_leaf
from finance_quant.persistence.database import database_url
from finance_quant.persistence.tasks import PgTaskStore, worker_lock

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL")
GENERATE = "/factor-research/samples"
LEGACY_GENERATE = "/factor-build/generate"


@pytest.fixture
def browser_database():
    url = database_url()
    assert url.database and (url.database.startswith("fq_") or url.database.endswith("_test"))
    name = "fq_search_ui_" + uuid.uuid4().hex
    admin = create_engine(url, isolation_level="AUTOCOMMIT", hide_parameters=True)
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(url.set(database=name), hide_parameters=True)
    try:
        yield engine
    finally:
        engine.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{name}" WITH (FORCE)'))
        admin.dispose()


def open_from_dashboard(page, origin, mobile):
    page.goto(origin)
    if mobile:
        page.get_by_role("button", name="打开导航").tap()
        nav = page.get_by_role("dialog", name="量化研究台")
    else:
        nav = page.locator(".app-sider")
    link = nav.get_by_role("link", name="因子筛选", exact=True)
    if mobile:
        expect(link).to_be_visible()
        assert link.bounding_box()["height"] >= 44
        link.tap()
    else:
        nav.get_by_role("link", name="文字转因子", exact=True).focus()
        page.keyboard.press("Tab")
        expect(link).to_be_focused()
        page.keyboard.press("Enter")
    expect(page).to_have_url(origin + "/factor-research")
    expect(page.get_by_role("heading", name="因子筛选", exact=True)).to_be_focused()
    main = page.locator("main")
    main.get_by_role("link", name="公式库", exact=True).click()
    main.get_by_role("link", name="使用说明", exact=True).click()
    main.get_by_role("link", name="自动生成候选", exact=True).click()
    expect(page).to_have_url(origin + GENERATE)
    expect(page.get_by_role("heading", name="自动生成候选", exact=True)).to_be_focused()


def lose_first_post(page, path, status):
    keys = []

    def receive(route):
        if route.request.method != "POST":
            return route.continue_()
        keys.append(route.request.headers["idempotency-key"])
        if len(keys) == 1:
            assert route.fetch().status == status
            return route.abort()
        return route.continue_()

    page.route(f"**{path}", receive)
    return keys


def refresh_and_choose_sample(page, data, width):
    expect(page.get_by_text("合成样例缺失或已变更", exact=False)).to_be_visible()
    expect(button(page, "开始生成候选")).to_have_count(0)
    refresh = button(page, "刷新")
    refresh_bounds = refresh.bounding_box()
    assert refresh_bounds["width"] >= 44 and refresh_bounds["height"] >= 44
    screen(page, f"search-unavailable-{width}")

    sample = install_sample(data)
    refresh.tap()
    combobox = page.get_by_role("combobox", name="已登记样例")
    selector = page.locator(".ant-select").filter(has=combobox)
    expect(selector).to_be_visible()
    assert selector.bounding_box()["height"] >= 44
    selector.tap()
    option = page.get_by_role("option", name=SAMPLE_ID, exact=True)
    expect(option).to_be_visible()
    screen(page, f"search-choose-{width}")
    option.tap()
    expect(option).to_be_hidden()
    start = button(page, "开始生成候选")
    expect(start).to_be_enabled()
    assert start.bounding_box()["height"] >= 44
    return sample


def observe_status(status):
    return status.evaluate_handle("""node => {
        const messages = [node.textContent];
        const observer = new MutationObserver(() => messages.push(node.textContent));
        observer.observe(node, {subtree: true, childList: true, characterData: true});
        return {node, messages, observer};
    }""")


def check_status_transition(status, observation, waiting, complete):
    expect(status).to_have_text(complete)
    assert status.evaluate("(node, observation) => node === observation.node", observation)
    messages = observation.evaluate("observation => observation.messages")
    assert messages[0] == waiting
    assert messages.count(waiting) == 1
    assert messages.count(complete) == 1
    observation.evaluate("observation => observation.observer.disconnect()")


def test_synthetic_search_and_explicit_save(browser_database, tmp_path_factory, monkeypatch, browser):
    engine = browser_database
    root = tmp_path_factory.mktemp("search") / "s"
    client, runs, data = service(monkeypatch, root, engine, migrate=True)
    with (
        serve(engine, root, data_root=data) as origin,
        browser.new_context(
            viewport={"width": 320, "height": 760}, is_mobile=True, has_touch=True, color_scheme="dark"
        ) as context,
    ):
        page = context.new_page()
        open_from_dashboard(page, origin, mobile=True)
        refresh_and_choose_sample(page, data, 320)
        start = button(page, "开始生成候选")
        expect(page.get_by_text("4 只股票 · 40 个交易日", exact=False)).to_be_visible()
        expect(page.get_by_text("12 个训练名额", exact=False)).to_be_visible()
        fit(page)

        start_keys = lose_first_post(page, FORMULAS + "/search", 202)
        start.tap()
        expect(page.get_by_text("无法连接后端服务", exact=False)).to_be_visible()
        task_id = queued(page, start.tap, FORMULAS + "/search")
        assert len(start_keys) == 2 and start_keys[0] == start_keys[1]
        page.unroute(f"**{FORMULAS}/search")
        expect(page).to_have_url(origin + GENERATE + f"?task={task_id}")
        search_status = page.locator("main").get_by_role("status")
        search_waiting = "等待工作进程启动。"
        expect(search_status).to_have_text(search_waiting)
        search_observation = observe_status(search_status)
        task_center = page.get_by_role("link", name="任务中心", exact=True)
        task_center.focus()
        for _ in range(2):
            with page.expect_response(lambda response: response.url.endswith(f"{TASKS}/{task_id}")):
                pass
        assert client.get(TASKS).json()["total"] == 1

        drain(engine, root, runs, data)
        result = client.get(f"{TASKS}/{task_id}").json()["result"]["formula_search"]
        expect(page.get_by_text("已完成 12 / 12", exact=False)).to_be_visible()
        check_status_transition(search_status, search_observation, search_waiting, "候选搜索已完成。")
        expect(page.get_by_text("验证段结果", exact=True)).to_be_visible()
        expect(page.get_by_text("留出段结果", exact=True)).to_have_count(0)
        expect(task_center).to_be_focused()
        assert result["outcome"] == "complete"
        assert len(result["candidates"]) == 6
        for fold, days, score in ((1, 3, "0.225"), (2, 2, "0.45")):
            matching = page.locator(".formula-search-list > li").filter(
                has=page.get_by_role("heading", name=f"动量 · {days} 日", exact=True)
            )
            expect(
                matching.get_by_text(f"第 {fold} 折 · 入选 · 有效日数 4 · 平均 Rank IC {score}", exact=False)
            ).to_be_visible()
        assert client.get(FORMULAS).json() == {"items": []}
        screen(page, "search-complete-320")

        action = button(page, "试算 动量 · 3 日")
        expect(action).to_be_enabled()
        preview_id = queued(page, action.tap, FORMULAS + "/preview")
        expect(page.get_by_role("heading", name="候选试算")).to_be_focused()
        assert parse_qs(urlsplit(page.url).query)["preview"] == [preview_id]
        expect(button(page, "保存公式")).to_have_count(0)
        preview_status = page.locator("#formula-search-preview").get_by_role("status")
        preview_waiting = "等待候选试算结果…"
        expect(preview_status).to_have_text(preview_waiting)
        preview_observation = observe_status(preview_status)
        task_center.focus()
        for _ in range(2):
            with page.expect_response(lambda response: response.url.endswith(f"{TASKS}/{preview_id}")):
                pass
        drain(engine, root, runs, data)
        values = page.locator(".formula-preview li")
        expect(values).to_have_count(20)
        check_status_transition(preview_status, preview_observation, preview_waiting, "候选试算已完成。")
        expect(task_center).to_be_focused()
        assert float(values.first.locator("code").inner_text()) == pytest.approx(11.11 / 10.72 - 1)
        assert client.get(FORMULAS).json() == {"items": []}
        screen(page, "search-preview-320")
        preview_url = page.url
        page.goto(origin + GENERATE + f"?task={task_id}&preview={task_id}")
        expect(page.get_by_text("试算与此搜索的封存候选不匹配。", exact=True)).to_be_visible()
        expect(button(page, "保存公式")).to_have_count(0)
        page.goto(preview_url)

        page.get_by_role("textbox", name="公式名称").fill("三日动量合成样例")
        save = button(page, "保存公式")
        save_keys = lose_first_post(page, FORMULAS, 201)
        save.tap()
        expect(page.get_by_text("无法连接后端服务", exact=False)).to_be_visible()
        expect(save).to_be_enabled()
        save.tap()
        expect(page.get_by_role("link", name="查看原始候选任务")).to_be_visible()
        assert len(save_keys) == 2 and save_keys[0] == save_keys[1]
        [entry] = client.get(FORMULAS).json()["items"]
        assert entry["revision"] == 1 and entry["source"] == "template"
        assert entry["template_source"]["search_task_id"] == task_id
        assert entry["template_source"]["preview_task_id"] == preview_id
        assert entry["template_source"]["trials_sha256"] == result["trials_sha256"]
        assert page.reload().status == 200
        expect(page.get_by_text("合成样例", exact=True)).to_be_visible()
        source = page.get_by_role("link", name="查看原始候选任务")
        expect(source).to_have_attribute("href", f"{GENERATE}?task={task_id}&preview={preview_id}")
        screen(page, "search-saved-320")
        source.tap()
        expect(values).to_have_count(20)
        assert page.reload().status == 200
        expect(values).to_have_count(20)
        page.get_by_role("link", name="任务中心", exact=True).tap()
        link = page.get_by_role("link", name="查看候选任务", exact=True)
        expect(link).to_have_attribute("href", GENERATE + f"?task={task_id}")
        link.tap()
        expect(page.get_by_text("已完成 12 / 12", exact=False)).to_be_visible()

        for width in (1440, 1366, 1024, 390):
            mobile = width <= 390
            with browser.new_context(
                viewport={"width": width, "height": 800 if mobile else 900},
                is_mobile=mobile,
                has_touch=mobile,
            ) as variant:
                other = variant.new_page()
                open_from_dashboard(other, origin, mobile)
                expect(other.get_by_text("4 只股票 · 40 个交易日", exact=False)).to_be_visible()
                fit(other)
                screen(other, f"search-form-{width}")
                assert other.request.get(origin + LEGACY_GENERATE).status == 404
                assert other.goto(origin + GENERATE + f"?task={task_id}").status == 200
                expect(other).to_have_url(origin + GENERATE + f"?task={task_id}")
                expect(other.get_by_text("已完成 12 / 12", exact=False)).to_be_visible()
                fit(other)
                screen(other, f"search-complete-{width}")


def test_search_terminal_states_do_not_offer_preview(browser_database, tmp_path_factory, monkeypatch, browser):
    engine = browser_database
    root = tmp_path_factory.mktemp("terminal") / "s"
    client, runs, data = service(monkeypatch, root, engine, migrate=True)
    script = root / "injected_scores.py"

    def drain_with_scores(source):
        script.write_text(
            "from finance_quant.application import rolling_validation, task_worker\n"
            + source
            + "rolling_validation._candidate_scores = scores\n"
            + "task_worker.main()\n",
            encoding="utf-8",
        )
        popen = subprocess.Popen
        with monkeypatch.context() as injected:
            injected.setattr(
                server.subprocess, "Popen", lambda cmd, **kw: popen([sys.executable, str(script), *cmd[3:]], **kw)
            )
            drain(engine, root, runs, data)

    with (
        serve(engine, root, data_root=data) as origin,
        browser.new_context(viewport={"width": 390, "height": 800}, is_mobile=True, has_touch=True) as context,
    ):
        page = context.new_page()
        page.goto(origin + GENERATE)
        sample = refresh_and_choose_sample(page, data, 390)
        start = button(page, "开始生成候选")
        task_id = queued(page, start.tap, FORMULAS + "/search")
        drain_with_scores("def scores(*args):\n    return {}\n")
        no_result = client.get(f"{TASKS}/{task_id}").json()["result"]["formula_search"]
        assert no_result["outcome"] == "no_comparable_candidates"
        expect(page.get_by_text("没有可比较的候选", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="试算", exact=False)).to_have_count(0)
        screen(page, "search-no-comparable-390")

        page.get_by_role("link", name="返回样例选择").click()
        task_id = queued(page, start.click, FORMULAS + "/search")
        drain_with_scores("def scores(*args):\n    raise ArithmeticError('injected candidate calculation error')\n")
        failed = client.get(f"{TASKS}/{task_id}").json()
        result = failed["result"]["formula_search"]
        assert failed["status"] == "failed" and result["outcome"] == "incomplete"
        failures = sum(
            fold["reason"] == "candidate_execution_failed"
            for candidate in result["candidates"]
            for fold in candidate["folds"]
        )
        assert failures == 1
        expect(page.get_by_text("候选计算失败", exact=False)).to_be_visible()
        expect(page.get_by_text("candidate_execution_failed", exact=False)).to_have_count(0)
        expect(page.get_by_role("button", name="试算", exact=False)).to_have_count(0)
        screen(page, "search-candidate-error-390")

        page.get_by_role("link", name="返回样例选择").click()
        task_id = queued(page, start.click, FORMULAS + "/search")
        queue = PgTaskStore(runs, engine=engine)
        with worker_lock(engine):
            assert queue.claim() == task_id
            queue.recover()
        interrupted = client.get(f"{TASKS}/{task_id}").json()
        assert interrupted["status"] == "interrupted"
        assert interrupted["error_details"]["stage"] == "prepare"
        expect(page.get_by_text("准备数据阶段", exact=False)).to_be_visible()
        expect(page.get_by_text("Worker 耗时未记录", exact=False)).to_be_visible()
        expect(page.get_by_role("button", name="试算", exact=False)).to_have_count(0)
        screen(page, "search-interrupted-390")

        page.get_by_role("link", name="返回样例选择").click()
        task_id = queued(page, start.click, FORMULAS + "/search")
        market = sample / snapshot_leaf(SAMPLE_ID) / "market.parquet"
        market.write_bytes(market.read_bytes() + b"changed")
        drain(engine, root, runs, data)
        failed = client.get(f"{TASKS}/{task_id}").json()
        assert failed["status"] == "failed" and failed["result"]["formula_search"]["outcome"] == "incomplete"
        expect(page.get_by_text("搜索未完成，以下为已记录进度。", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="试算", exact=False)).to_have_count(0)
        assert client.get(FORMULAS).json() == {"items": []}
        assert page.request.get(origin + LEGACY_GENERATE + "/unknown").status == 404
        screen(page, "search-failed-390")
