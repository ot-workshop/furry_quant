"""Exercise training and candidate navigation against real routes and a Qlib result."""

from __future__ import annotations

import os
import re
import shutil
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tests" / "integration")]

from test_forward_registration_browser import serve  # noqa: E402

from finance_quant.alpha_lab.artifacts import (  # noqa: E402
    TRAIN_SELECTION,  # noqa: E402
    create_archive,
    folder,
    read,
    write,
)
from finance_quant.alpha_lab.config import Plan  # noqa: E402
from finance_quant.alpha_lab.data import version_for  # noqa: E402
from finance_quant.alpha_lab.selection import selection_basis  # noqa: E402
from finance_quant.application.task_worker import run_task  # noqa: E402
from finance_quant.checksums import canonical_json_sha256  # noqa: E402
from finance_quant.data.market import freeze_market_snapshot  # noqa: E402
from finance_quant.persistence.results import PgResultStore  # noqa: E402
from finance_quant.persistence.tasks import PgTaskStore  # noqa: E402
from support.monthly_weights_fixture import (  # noqa: E402  # noqa: E402
    CODES,
    SNAPSHOT_LEAF,
    create_fixture,
    published_fixed_pool,
)

pytest_plugins = ("test_forward_registration_browser", "test_postgres_runtime")
pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL")


def save_seal(root, model, plan, picks):

    payload = {"picks": picks}
    model.update(
        selection_policy=TRAIN_SELECTION,
        selected_ids=[r["formula_id"] for r in picks],
        selection_sha256=canonical_json_sha256(payload),
    )
    write(
        root / "selection-freeze.json",
        {
            "basis": selection_basis(plan, model["snapshot"], root.name),
            "selection": payload,
            "sha256": model["selection_sha256"],
        },
    )
    write(root / "model.json", model)


@pytest.fixture
def navigation_archive(tmp_path):
    data, _ = create_fixture(tmp_path / "fixture")
    frozen = freeze_market_snapshot(data, data / SNAPSHOT_LEAF)
    plan = Plan.model_validate(
        {
            "data": {"snapshot_id": frozen.inputs[3]["id"], "codes": CODES, "fields": ["close", "volume"]},
            "periods": {
                "train": ["2024-09-03", "2024-11-22"],
                "validation": ["2024-11-26", "2025-02-04"],
            },
            "backtest": {"topk": 3, "impact_cost": 0.0007, "min_cost": 6.5},
            "reward": {"risk_free_rate": 0.051},
        }
    )
    runs = tmp_path / "runs"
    model_id = "candidate-navigation"
    root = folder(runs, model_id)
    expression = "rolling_mean(close, 5)"
    formula_id = version_for(expression, plan.data.fields).id
    write(
        root / "model.json",
        {
            "id": model_id,
            "name": "单因子补跑导航样例",
            "source": "trained",
            "status": "published",
            "runtime": {"device": "cpu", "updates": 1, "parameters": 512, "training_seconds": 2},
            "plan": plan.model_dump(mode="json"),
            "snapshot": frozen.binding(),
            "candidate_count": 1,
            "selected_ids": [],
        },
    )
    save_seal(
        root, read(root / "model.json"), plan, [{"formula_id": formula_id, "expression": expression, "goal": "sharpe"}]
    )
    with create_archive(root / "candidates.sqlite3") as archive:
        archive.execute(
            "INSERT INTO candidates (formula_id,expression,sample_count,validation_net,selection_net,selected_goal,selection_order) VALUES (?,?,1,0.01,0.02,'sharpe',1)",
            (formula_id, expression),
        )

    return data, model_id, formula_id, expression


@pytest.mark.parametrize("width", [1440, 390])
def test_training_navigation_keeps_task_and_workbench_links_distinct(
    engine, browser, tmp_path, navigation_archive, width
):
    data, model_id, _, _ = navigation_archive
    home = "/factor-research"
    detail = f"{home}/training/{model_id}"
    new = f"{home}/training/new"
    candidate = f"{home}/candidates/{model_id}"

    other_model = "z-other-model"
    runs = tmp_path / "runs"
    original = folder(runs, model_id)
    other = folder(runs, other_model)
    write(other / "model.json", {**read(original / "model.json"), "id": other_model, "name": "另一训练"})
    shutil.copyfile(original / "candidates.sqlite3", other / "candidates.sqlite3")
    pages = [
        (detail, model_id, "page"),
        (f"{new}?parent={model_id}", model_id, "location"),
        (candidate, model_id, None),
        (f"{home}/candidates/{other_model}", other_model, None),
        (f"{home}/training/task-00000000000000000000000000000000", "task-00000000000000000000000000000000", "page"),
    ]
    with (
        serve(engine, tmp_path, data_root=data) as origin,
        browser.new_context(viewport={"width": width, "height": 900}) as browser_context,
    ):
        page = browser_context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        nav = page.get_by_role("navigation", name="因子工作台流程")
        training_link = nav.get_by_role("link", name="训练与模型", exact=True)
        back = page.get_by_role("link", name="返回因子筛选", exact=True)
        for route, owner, current in pages:
            page.goto(origin + route)
            expected_detail = f"{home}/training/{owner}"
            expect(training_link).to_have_attribute("href", expected_detail)
            assert training_link.get_attribute("aria-current") == current
            expect(back).to_have_attribute("href", home)
            expect(nav.get_by_text("组合回测", exact=True)).to_have_count(0)
            training_link.click()
            expect(page).to_have_url(origin + expected_detail)
            if route != expected_detail:
                page.go_back()
                expect(page).to_have_url(origin + route)
            back.click()
            expect(page).to_have_url(origin + home)
            expect(page.get_by_role("heading", name="因子筛选", exact=True)).to_be_visible()
        page.goto(origin + new)
        expect(nav).to_have_count(0)
        back.click()
        expect(page).to_have_url(origin + home)
        page.goto(f"{origin}{home}/training")
        expect(training_link).to_have_attribute("href", home)
        assert not errors, errors


def test_candidate_qlib_backfill_opens_from_dashboard_and_links_back(engine, browser, tmp_path, navigation_archive):
    data, model_id, formula_id, expression = navigation_archive
    candidates_path = f"/factor-research/candidates/{model_id}"
    runs = tmp_path / "runs"
    queue = PgTaskStore(runs, engine=engine)
    store = PgResultStore(runs, engine=engine, storage_root=tmp_path)

    with (
        serve(engine, tmp_path, data_root=data) as origin,
        browser.new_context(viewport={"width": 1440, "height": 900}) as browser_context,
    ):
        page = browser_context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{origin}{candidates_path}?candidate={formula_id}")
        drawer = page.get_by_role("dialog", name="公式详情")
        expect(drawer.get_by_text(expression, exact=True)).to_be_visible()
        with page.expect_response(
            lambda response: response.request.method == "POST" and response.url.endswith("/validation-tasks")
        ) as accepted:
            drawer.get_by_role("button", name="补跑单因子 Qlib 回测", exact=True).click()
        assert accepted.value.status == 202, accepted.value.text()
        task_id = accepted.value.json()["id"]
        assert queue.claim(worker_id="browser-navigation-test") == task_id
        run_task(runs, data, task_id, task_store=queue, result_store_factory=lambda: store, storage_root=tmp_path)
        task = queue.get(task_id)
        assert task["status"] == "succeeded", task["error"]
        run_id = task["result"]["validation_runs"][formula_id]
        run_path = f"/backtests/{run_id}"
        expect(drawer.get_by_role("link", name="查看完整回测")).to_have_attribute("href", run_path)

        report = store.get("backtests", run_id)
        net = report["summary"]["metrics"]["total_return"]
        assert abs(net - 0.01) > 0.0001
        expect(drawer.get_by_text(f"{net:.2%}", exact=True)).to_be_visible()
        expect(drawer.get_by_text("原验证净收益", exact=False)).to_be_visible()
        page.goto(origin)
        recent = page.get_by_role("region", name="最近回测表")
        recent.locator(f'a[href="{run_path}"]').click()
        expect(page).to_have_url(origin + run_path)
        chart = page.get_by_role("img", name=re.compile("策略净值与基准净值走势"))
        expect(chart).to_be_visible()
        page.get_by_role("button", name="保存公式并新建研究").click()
        expect(page.get_by_text("探索性回测", exact=False).first).to_be_visible()
        expect(page.get_by_role("button", name="提交研究")).to_be_enabled()
        page.goto(origin + run_path)
        expect(chart).to_be_visible()
        with page.expect_response(lambda response: f"{run_path}/trades?" in response.url) as trades:
            page.get_by_role("tab", name="成交", exact=True).click()
        assert trades.value.ok
        assert trades.value.json()["items"]
        expect(page.get_by_role("tabpanel").get_by_role("row").nth(1)).to_be_visible()

        page.reload()
        source = page.get_by_role("link", name="查看原候选公式", exact=True)
        candidate_path = f"{candidates_path}?candidate={formula_id}&validation={task_id}"
        expect(source).to_have_attribute("href", candidate_path)
        source.click()
        expect(drawer.get_by_text(expression, exact=True)).to_be_visible()
        drawer.get_by_role("link", name="查看完整回测").click()
        expect(chart).to_be_visible()

        page.get_by_role("link", name="查看单因子补跑任务", exact=True).click()
        expect(page).to_have_url(f"{origin}/tasks?focus={task_id}")
        # A second, independent Qlib run for the same formula must not redirect this historical entry.
        submitted = page.request.post(
            f"{origin}/api/v1/alpha-lab/models/{model_id}/validation-tasks",
            data={"candidate_ids": [formula_id]},
            headers={"Idempotency-Key": "repeat-candidate-qlib"},
        )
        assert submitted.status == 202, submitted.text()
        newer = submitted.json()["id"]
        assert newer != task_id and queue.claim(worker_id="browser-navigation-test") == newer
        run_task(runs, data, newer, task_store=queue, result_store_factory=lambda: store, storage_root=tmp_path)
        second_run = queue.get(newer)["result"]["validation_runs"][formula_id]
        assert second_run != run_id
        assert read(folder(runs, model_id) / "model.json")["validation_runs"][formula_id] == second_run
        page.reload()
        task_result = page.locator(f'[data-task-id="{task_id}"]').get_by_role("link", name="查看单因子回测", exact=True)
        expect(task_result).to_have_attribute("href", candidate_path)
        task_result.click()
        expect(drawer.get_by_text(expression, exact=True)).to_be_visible()
        expect(drawer.get_by_role("link", name="查看完整回测")).to_have_attribute("href", run_path)
        drawer.get_by_role("button", name="关闭", exact=True).click()
        expect(drawer).not_to_be_visible()
        expect(page).to_have_url(origin + candidates_path + "?validation=" + task_id)
        expect(page.get_by_role("link", name="任务详情", exact=True)).to_have_attribute(
            "href", "/tasks?focus=" + task_id
        )
        page.goto(origin + run_path)
        page.get_by_role("link", name="查看原候选公式", exact=True).click()
        expect(drawer.get_by_role("link", name="查看完整回测")).to_have_attribute("href", run_path)
        page.goto(f"{origin}{candidates_path}?candidate={formula_id}&validation={newer}")
        expect(drawer.get_by_role("link", name="查看完整回测")).to_have_attribute("href", "/backtests/" + second_run)
        page.goto(f"{origin}{candidates_path}?candidate=other&validation={task_id}")
        expect(page.get_by_text("该公式不属于本次回测")).to_be_visible()
        expect(page.get_by_role("link", name="查看完整回测")).to_have_count(0)
        (saved,) = page.request.get(f"{origin}/api/v1/formulas").json()["items"]
        page.goto(f"{origin}/formulas/{saved['id']}?revision={saved['revision']}&view=research")
        expect(page.get_by_text("训练来源与可行性", exact=True)).to_be_visible()
        expect(page.get_by_text("大模型分析", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="当前验证账户")).to_have_attribute(
            "href", f"{candidates_path}?candidate={formula_id}&run={second_run}"
        )
        expect(page.get_by_role("link", name="历史验证账户")).to_have_attribute(
            "href", f"{candidates_path}?candidate={formula_id}&run={run_id}"
        )
        expect(page.locator(f'a[href="{run_path}"]')).to_be_visible()
        expect(page.locator(f'a[href="/backtests/{second_run}"]')).to_be_visible()
        assert not errors, errors


def test_task_list_paging_backlinks_and_validation_owner(engine, tmp_path, browser, navigation_archive):
    data, model, formula, _ = navigation_archive
    queue = PgTaskStore(tmp_path / "runs", engine=engine)
    plan = read(folder(tmp_path / "runs", model) / "model.json")["plan"]
    ids = []
    for i in range(104):
        task = queue.create(
            {"name": "同名训练", "formula_action": "conditioned_alpha_training"},
            {"mode": "conditioned_alpha_training", "plan": plan},
            f"nav-training-{i:04d}",
        )
        key = task["id"]
        assert queue.claim(worker_id="test-nav") == key
        if i == 0:
            queue.finish(key, "interrupted", result={"alpha_lab_model": key})
        else:
            queue.finish(key, "failed", error="测试异常")
        ids.append(key)

    with serve(engine, tmp_path, data_root=data) as origin, browser.new_context() as context:
        page = context.new_page()
        page.goto(origin + "/tasks")
        expect(page.get_by_text("全部 104", exact=True)).to_be_visible()
        expect(page.get_by_text("已暂停 1", exact=True)).to_be_visible()
        page.get_by_text("失败/中断 103", exact=True).click()
        page.locator('.ant-pagination-item[title="6"]').click()
        entry = page.locator(f'[data-task-id="{ids[1]}"]')
        entry.get_by_text("详情", exact=True).click()
        expect(entry.locator(".task-row-detail")).to_contain_text(ids[1])
        entry.get_by_text("查看训练", exact=True).click()
        expect(page).to_have_url(f"{origin}/factor-research/training/{ids[1]}")
        expect(page.locator(".alpha-lab .ant-alert").get_by_text("测试异常", exact=True)).to_be_visible()
        page.get_by_text("返回任务中心", exact=True).click()
        expect(page.locator(".ant-pagination-item-active")).to_have_text("6")
        expect(page.locator(".ant-segmented-item-selected")).to_have_text("失败/中断 103")
        expect(entry.locator(".task-row-detail")).to_contain_text(ids[1])
        expect(entry).to_be_focused()
        page.goto(origin + "/tasks?focus=" + ids[0])
        paused = page.locator(f'[data-task-id="{ids[0]}"]')
        expect(paused.get_by_text("已暂停", exact=True)).to_be_visible()
        expect(paused.get_by_text("未记录原因")).to_have_count(0)
        expect(paused.get_by_text("查看候选")).to_have_count(0)
        page.goto(origin + f"/factor-research/candidates/{model}?candidate={formula}&validation={ids[1]}")
        expect(page.get_by_text("补跑任务与模型不匹配")).to_be_visible()


def test_batch_links_stay_with_the_original_receipt(engine, tmp_path, browser, navigation_archive):
    data, model, formula, _ = navigation_archive
    queue = PgTaskStore(tmp_path / "runs", engine=engine)
    other = "formula-" + "d" * 64

    def finish(key, runs, failures):
        request = {
            "name": "同名补跑",
            "formula_action": "conditioned_alpha_validation",
            "model_id": model,
            "candidate_ids": [*runs, *failures],
        }
        task = queue.create(
            request,
            {"mode": request["formula_action"], "model_id": model, "candidate_ids": request["candidate_ids"]},
            key,
        )
        assert queue.claim(worker_id="nav-batch") == task["id"]
        queue.finish(
            task["id"],
            "succeeded",
            result={"alpha_lab_model": model, "validation_runs": runs, "validation_failures": failures},
        )
        return task["id"]

    batch = finish("nav-batch-receipt-1", {formula: "earlier-report"}, {other: "缺少当次数据"})
    finish("nav-batch-receipt-2", {formula: "newer-report"}, {})
    with serve(engine, tmp_path, data_root=data) as origin, browser.new_context() as context:
        page = context.new_page()
        page.goto(origin + "/tasks")
        entry = page.locator(f'[data-task-id="{batch}"]')
        expect(entry.get_by_text("部分完成", exact=True)).to_be_visible()
        entry.get_by_text("查看本批结果", exact=True).click()
        expect(page).to_have_url(f"{origin}/factor-research/candidates/{model}?validation={batch}")
        expect(page.get_by_role("link", name="打开回测")).to_have_attribute("href", "/backtests/earlier-report")
        expect(page.get_by_text("缺少当次数据", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="任务详情")).to_have_attribute("href", "/tasks?focus=" + batch)
        expect(page.locator('a[href*="newer-report"]')).to_have_count(0)
        nav = page.get_by_role("navigation", name="因子工作台流程")
        nav.get_by_role("link", name="训练与模型").click()
        expect(page).to_have_url(f"{origin}/factor-research/training/{model}")
        nav.get_by_role("link", name="候选公式").click()
        expect(page).to_have_url(f"{origin}/factor-research/candidates/{model}?validation={batch}")
        expect(page.get_by_role("link", name="打开回测")).to_have_attribute("href", "/backtests/earlier-report")
        page.get_by_role("link", name="返回任务中心").click()
        expect(page).to_have_url(origin + "/tasks")
        expect(entry).to_be_focused()


def test_training_controls_target_one_job_among_identical_names(engine, tmp_path, browser, navigation_archive):
    data, model, _, _ = navigation_archive
    runs = tmp_path / "runs"
    queue = PgTaskStore(runs, engine=engine)
    plan = read(folder(runs, model) / "model.json")["plan"]
    mode = "conditioned_alpha_training"

    def create(key):
        return queue.create({"name": "同名训练", "formula_action": mode}, {"mode": mode, "plan": plan}, key)["id"]

    running = create("controls-running")
    assert queue.claim(worker_id="controls") == running
    queued = create("controls-queued")
    with serve(engine, tmp_path, data_root=data) as origin, browser.new_context() as context:
        page = context.new_page()
        page.goto(origin + "/tasks")
        first = page.locator(f'[data-task-id="{running}"]')
        second = page.locator(f'[data-task-id="{queued}"]')
        expect(first.get_by_text("保存并暂停", exact=True)).to_be_visible()
        expect(second.get_by_text("保存并暂停", exact=True)).to_have_count(0)
        second.get_by_text("取消排队", exact=True).click()
        confirm = page.locator(".ant-popconfirm:visible .ant-btn-primary")
        with page.expect_response(f"{origin}/api/v1/research/tasks/{queued}/cancel") as reply:
            confirm.click()
        assert reply.value.ok
        assert queue.get(queued)["status"] == "cancelled"
        assert queue.get(running)["status"] == "running"
        assert not queue.alpha_search_stop_requested(running)
        first.get_by_text("查看训练", exact=True).click()
        expect(page).to_have_url(f"{origin}/factor-research/training/{running}")
        page.get_by_text("保存并暂停", exact=True).click()
        with page.expect_response(f"{origin}/api/v1/alpha-lab/tasks/{running}/pause") as reply:
            confirm.click()
        assert reply.value.ok
        assert queue.alpha_search_stop_requested(running)
        assert not queue.alpha_search_stop_requested(queued)
        assert queue.get(queued)["status"] == "cancelled"


def test_training_detail_save_and_bulk_share_origin(engine, browser, tmp_path, navigation_archive):
    data, model, formula, _ = navigation_archive
    with serve(engine, tmp_path, data_root=data) as origin, browser.new_context() as session:
        page = session.new_page()
        url = f"{origin}/factor-research/candidates/{model}"
        page.goto(url + f"?candidate={formula}")
        with page.expect_response(lambda r: r.url.endswith("/formulas/from-training")) as receipt:
            page.get_by_role("dialog", name="公式详情").get_by_role("button", name="保存到公式库").click()
        assert receipt.value.status == 200
        (saved,) = receipt.value.json()["items"]
        assert saved["training_source"]["model_id"] == model
        page.goto(url)
        page.get_by_role("button", name="保存至因子库").click()
        expect(page).to_have_url(origin + "/formulas/" + saved["id"])
        expect(page.get_by_role("link", name="训练入选 · " + model)).to_have_attribute(
            "href", f"/factor-research/candidates/{model}?candidate={formula}"
        )
        assert len(session.request.get(origin + "/api/v1/formulas").json()["items"]) == 1


def test_candidate_seed_and_mutation_preserve_parent(engine, browser, tmp_path, navigation_archive):
    data, model, formula, expression = navigation_archive
    with serve(engine, tmp_path, data_root=data) as origin, browser.new_context() as session:
        page = session.new_page()
        page.goto(f"{origin}/factor-research/candidates/{model}?candidate={formula}")
        page.get_by_role("link", name="作为种子新建训练").click()
        text = page.get_by_placeholder("rolling_mean(roe_ttm, 5)")
        expect(text).to_have_value(expression)
        expect(page.get_by_label("训练期开始", exact=True)).to_have_value("2024-09-03")
        expect(page.get_by_label("验证期开始", exact=True)).to_have_value("2024-11-26")
        expect(page.get_by_label("留出期开始", exact=True)).to_have_count(0)
        page.get_by_text("基于种子生成变异公式", exact=True).click()
        with page.expect_response(lambda r: r.url.endswith("/mutations")) as result:
            page.get_by_role("button", name="生成变体").click()
        assert result.value.status == 200, result.value.text()
        page.locator('input[aria-label="选择变体加入种子"]').click()
        page.locator(".ant-select-dropdown:visible").get_by_text("rolling_mean(close, 10)", exact=True).click()
        page.keyboard.press("Escape")
        page.get_by_role("button", name="加入所选变体").click()
        expect(text).to_have_value(expression + "\nrolling_mean(close, 10)")


def test_transfer_frozen_formula_to_research_and_comparison(engine, browser, tmp_path, navigation_archive):
    data, model, formula, _ = navigation_archive
    runs = tmp_path / "runs"
    queue = PgTaskStore(runs, engine=engine)
    store = PgResultStore(runs, engine=engine, storage_root=tmp_path)
    with serve(engine, tmp_path, data_root=data) as origin, browser.new_context() as session:
        page = session.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        for button, submit, endpoint in (
            ("加入新建研究", "提交研究", "tasks"),
            ("加入方案比较", "提交方案比较", "experiments"),
        ):
            page.goto(f"{origin}/factor-research/candidates/{model}")
            with page.expect_response(lambda r: r.url.endswith("/formulas/from-training")) as handoff:
                page.get_by_role("button", name=re.compile(button)).click()
            assert handoff.value.status == 200, handoff.value.text()
            [saved] = handoff.value.json()["items"]
            assert saved["formula_id"] == formula
            expect(page.get_by_text(re.compile("探索性(回测|比较)")).first).to_be_visible()
            submit_button = page.get_by_role("button", name=re.compile(f"{submit}$"))
            if endpoint == "experiments":
                expect(submit_button).to_be_disabled()
                expect(page.get_by_label("训练段结束", exact=True)).to_have_value("2024-11-22")
                page.get_by_role("button", name="添加动量对照").click()
            expect(submit_button).to_be_enabled()
            with page.expect_response(
                lambda r, endpoint=endpoint: r.request.method == "POST" and r.url.endswith("/research/" + endpoint)
            ) as posted:
                submit_button.click()
            reply = posted.value
            assert reply.status == 202, reply.text()
            payload = reply.request.post_data_json
            assert sorted(payload["data"]["codes"]) == sorted(CODES)
            assert payload["backtest"]["topk"] == 3
            assert payload["backtest"]["risk_free_rate"] == 0.051
            assert payload["backtest"]["impact_cost"] == 0.0007
            assert payload["backtest"]["min_cost"] == 6.5
            if endpoint == "experiments":
                assert payload["plan"]["periods"]["train"]["end"] == "2024-11-22"
                assert payload["plan"]["periods"]["validation"]["start"] == "2024-11-26"
            factors = payload["plan"]["candidates"][0]["factors"] if "plan" in payload else payload["factors"]
            assert factors[0]["saved_formula"] == {"id": saved["id"], "revision": 1, "formula_id": formula}
            task_id = reply.json()["id"]
            assert queue.claim() == task_id
            run_task(
                runs, data, task_id, task_store=queue, result_store_factory=lambda *_: store, storage_root=tmp_path
            )
            task = queue.get(task_id)
            assert task["status"] == "succeeded", task.get("error")
            result = task["result"]
            if "plan" in payload:
                report = store.get("experiments", result["experiment_run_id"])
                assert [row["period"] for row in report["rows"]] == ["train", "train", "validation"]
                assert report["rows"][-1]["candidate_id"] == report["selection"]["candidate_id"]
                run_id = next(
                    row["backtest_run_id"]
                    for row in report["rows"]
                    if row["period"] == "train" and row["candidate_id"] == "selected"
                )
                source = session.request.get(f"{origin}/api/v1/backtests/{run_id}/research-sources").json()["items"][0]
                assert source["task_id"] == task_id and source["request"]["backtest"]["end"] == "2024-11-22"
                assert source["request"]["factors"][0]["saved_formula"]["formula_id"] == formula
            else:
                account = store.get("backtests", result["backtest_run_id"])
                assert account["trades"] and account["equity"][1]["date"] == "2024-11-26"
                assert account["performance"]["methodology"]["annual_risk_free_rate"] == 0.051
        assert len(session.request.get(origin + "/api/v1/formulas").json()["items"]) == 1
        assert not errors, errors


def test_reselect_from_candidates_tracks_new_job_and_preserves_source(engine, browser, tmp_path, navigation_archive):
    data, model_id, formula_id, _ = navigation_archive
    runs = tmp_path / "runs"
    manifest = folder(runs, model_id) / "model.json"
    write(manifest, {**read(manifest), "status": "succeeded"})  # Original import script's state.
    queue = PgTaskStore(runs, engine=engine)
    store = PgResultStore(runs, engine=engine, storage_root=tmp_path)
    with serve(engine, tmp_path, data_root=data) as origin, browser.new_context() as session:
        page = session.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{origin}/factor-research/candidates/{model_id}")
        page.get_by_role("button", name="从档案重选").click()
        dialog = page.get_by_role("dialog", name="从候选档案重新选优")
        expect(dialog).to_be_visible()
        with page.expect_response(lambda response: response.url.endswith(f"/models/{model_id}/reselect")) as accepted:
            dialog.get_by_role("button", name="新建重选任务").click()
        assert accepted.value.status == 202, accepted.value.text()
        identifier = accepted.value.json()["id"]
        expect(page).to_have_url(f"{origin}/factor-research/training/{identifier}")
        expect(page.get_by_text("重选进度", exact=True)).to_be_visible()
        assert queue.claim(worker_id="browser-reselection") == identifier
        run_task(runs, data, identifier, task_store=queue, result_store_factory=lambda: store, storage_root=tmp_path)
        assert queue.get(identifier)["status"] == "succeeded", queue.get(identifier).get("error")
        expect(page.get_by_text("归档重选结果", exact=True)).to_be_visible(timeout=15000)
        expect(page.get_by_text("续训", exact=True)).to_have_count(0)
        page.get_by_role("link", name="查看候选").click()
        expect(page).to_have_url(f"{origin}/factor-research/candidates/{identifier}")
        assert read(folder(runs, identifier) / "model.json")["selected_ids"] == [formula_id]
        assert read(folder(runs, model_id) / "model.json")["selected_ids"] == [formula_id]
        assert not errors


def test_ordinary_allocation_form_submission_receipts_and_reuse(engine, browser, tmp_path):
    data, runs = tmp_path / "data", tmp_path / "runs"
    published_fixed_pool(tmp_path, data)
    queue = PgTaskStore(runs, engine=engine)
    store = PgResultStore(runs, engine=engine, storage_root=tmp_path)
    with (
        serve(engine, tmp_path, data_root=data) as origin,
        browser.new_context(viewport={"width": 1520, "height": 1080}) as context,
    ):
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{origin}/research/new")
        expect(page.get_by_text("固定权重", exact=True).first).to_be_visible()
        expect(page.get_by_text("动态权重对照", exact=True)).to_have_count(0)
        expect(page.get_by_text("月度动态权重（合成试验）", exact=True)).to_have_count(0)
        page.get_by_text("动态权重", exact=True).first.click()
        expect(page.get_by_text("单次最大变动", exact=True)).to_be_visible()
        lower = page.locator('input[aria-label$="下限"]').first
        lower.fill("95")
        lower.press("Tab")
        submit = page.get_by_role("button", name="提交研究")
        expect(submit).to_be_disabled()
        lower.fill("15")
        lower.press("Tab")
        step = page.get_by_label("单次最大变动", exact=True)
        step.fill("5")
        step.press("Tab")
        page.locator('[aria-label="统一调权周期"]').get_by_text("每日", exact=True).click()
        page.locator('[aria-label$="调权周期"]').last.get_by_text("每月", exact=True).click()
        page.get_by_text("估计窗口与证据范围", exact=True).click()
        warm = page.get_by_label("调权历史起点", exact=True)
        earliest = warm.get_attribute("min")
        assert earliest and earliest < warm.get_attribute("max")
        warm.fill(earliest)
        expect(submit).to_be_enabled()
        step.evaluate("element=>element.scrollIntoView({block:'center'})")
        page.screenshot(path=tmp_path / "allocation-config.png", animations="disabled")
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/research/tasks")
        ) as response:
            submit.click()
        created = response.value
        assert created.status == 202, created.text()
        task_id = created.json()["id"]
        policy = created.json()["request"]["allocation"]
        assert policy["frequency"] == "daily" and policy["rules"]["maximum_change"] == 0.05
        assert policy["weight_start"] == earliest
        assert any(limit.get("frequency") == "monthly" for limit in policy["limits"].values())
        assert any(limit["minimum"] == 0.15 for limit in policy["limits"].values())
        assert queue.claim(worker_id="allocation-browser-test") == task_id
        run_task(runs, data, task_id, task_store=queue, result_store_factory=lambda *_: store, storage_root=tmp_path)
        task = queue.get(task_id)
        assert task["status"] == "succeeded", task.get("error")
        account_id = task["result"]["backtest_run_id"]
        account = store.get("backtests", account_id)
        periods = account["metadata"]["allocation"]["periods"]
        assert account["trades"] and len(periods) > 8
        prehistory = account["metadata"]["allocation"]["warmup_periods"]
        assert prehistory[0]["first_execution"] == earliest
        assert (
            prehistory[-1]["last_execution"]
            < periods[0]["first_execution"]
            == created.json()["request"]["backtest"]["start"]
        )
        page.goto(f"{origin}/backtests/{account_id}")
        expect(page.get_by_role("img", name="各期因子权重")).to_be_visible()
        expect(page.get_by_role("cell", name=periods[0]["first_execution"], exact=True).first).to_be_visible()
        page.locator(".ant-table-row-expand-icon").first.click()
        expect(page.get_by_text("Rank IC 均值", exact=True).first).to_be_visible()
        page.screenshot(path=tmp_path / "allocation-result.png", animations="disabled")
        page.get_by_role("link", name="用此配置新建研究").click()
        expect(page).to_have_url(f"{origin}/research/new?backtest={account_id}")
        expect(page.get_by_text("已载入任务", exact=False).first).to_be_visible()
        expect(step).to_have_value("5.00")
        expect(lower).to_have_value("15.00")
        page.get_by_text("估计窗口与证据范围", exact=True).click()
        expect(warm).to_have_value(earliest)
        page.get_by_text("固定权重", exact=True).first.click()
        expect(step).to_have_count(0)
        expect(submit).to_be_enabled()

        page.goto(f"{origin}/experiments/new?mode=comparison&from={task_id}")
        expect(page.locator('input[value="同因子固定权重"]')).to_be_visible()
        expect(step).to_have_value("5.00")
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/research/experiments")
        ) as comparison:
            page.get_by_role("button", name="运行收益对照").click()
        posted = comparison.value
        assert posted.status == 202, posted.text()
        base, control = posted.request.post_data_json["plan"]["candidates"]
        assert base["factors"] == control["factors"]
        assert base["allocation"]["weight_start"] == earliest
        assert "allocation" not in control
        compare_id = posted.json()["id"]
        assert queue.claim(worker_id="paired-browser-test") == compare_id
        run_task(runs, data, compare_id, task_store=queue, result_store_factory=lambda *_: store, storage_root=tmp_path)
        paired = queue.get(compare_id)
        assert paired["status"] == "succeeded", paired.get("error")
        comparison_id = paired["result"]["experiment_run_id"]
        saved = store.get("experiments", comparison_id)
        assert len(saved["rows"]) == 4
        for item in saved["rows"]:
            actual = store.get("backtests", item["backtest_run_id"])
            if item["candidate_id"] == "base":
                assert actual["metadata"]["allocation"]["periods"] == periods
                assert actual["trades"] == account["trades"]
                assert actual["equity"] == account["equity"]
            else:
                assert "allocation" not in actual["metadata"]
        page.goto(f"{origin}/experiments/{comparison_id}")
        expect(page.get_by_text("同因子固定权重", exact=False).first).to_be_visible()
        assert not errors


def test_dynamic_split_submission_pins_formula_and_opens_matching_account(engine, browser, tmp_path):
    data, runs = tmp_path / "data", tmp_path / "runs"
    published_fixed_pool(tmp_path, data)
    queue = PgTaskStore(runs, engine=engine)
    store = PgResultStore(runs, engine=engine, storage_root=tmp_path)
    with (
        serve(engine, tmp_path, data_root=data) as origin,
        browser.new_context(viewport={"width": 1520, "height": 1080}) as ctx,
    ):
        response = ctx.request.post(
            f"{origin}/api/v1/formulas",
            data={"name": "比较用动量", "expression": "close / lag(close, 3) - 1"},
            headers={"Idempotency-Key": "split-browser-formula", "Origin": origin},
        )
        assert response.status == 201, response.text()
        entry = response.json()
        page = ctx.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{origin}/experiments/new")
        for label, day in (("验证段开始", "2024-11-26"),):
            picker = page.get_by_label(label, exact=True)
            picker.fill(day)
            picker.press("Enter")
            expect(picker).to_have_value(day)
        select = page.locator('input[aria-label="选择因子"]').first
        select.click()
        select.fill("比较用动量")
        page.locator(".ant-select-dropdown:visible").get_by_text("比较用动量 · 第 1 版", exact=True).click()
        select.press("Escape")
        page.get_by_role("button", name="设为等权").first.click()
        page.get_by_text("动态权重", exact=True).first.click()
        period = page.get_by_role("spinbutton", name="收益标签持有期").first
        period.fill("3")
        period.press("Tab")
        button = page.get_by_role("button", name="提交方案比较")
        expect(button).to_be_enabled()
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/research/experiments")
        ) as posted:
            button.click()
        reply = posted.value
        assert reply.status == 202, reply.text()
        task_id = reply.json()["id"]
        chosen = reply.request.post_data_json["plan"]["candidates"]
        assert "holdout_start" not in chosen[0]["allocation"]
        assert chosen[0]["allocation"]["holding_sessions"] == 3
        assert "allocation" not in chosen[1]
        ref = next(item["saved_formula"] for item in chosen[0]["factors"] if "saved_formula" in item)
        assert ref == {"id": entry["id"], "revision": 1, "formula_id": entry["formula_id"]}
        assert queue.claim(worker_id="split-browser-test") == task_id
        run_task(runs, data, task_id, task_store=queue, result_store_factory=lambda *_: store, storage_root=tmp_path)
        task = queue.get(task_id)
        assert task["status"] == "succeeded", task.get("error")
        run_id = task["result"]["experiment_run_id"]
        report = store.get("experiments", run_id)
        assert len(report["rows"]) == 3 and report["rows"][-1]["period"] == "validation"
        row = next(r for r in report["rows"] if r["candidate_id"] == chosen[0]["id"] and r["period"] == "train")
        ledger = store.get("backtests", row["backtest_run_id"])
        assert ledger["trades"] and ledger["metadata"]["allocation"]["policy"]["holding_sessions"] == 3
        page.goto(f"{origin}/experiments/{run_id}")
        expect(page.get_by_text("比较用动量", exact=False).first).to_be_visible()
        page.locator(f'a[href="/backtests/{row["backtest_run_id"]}"]').first.click()
        expect(page.get_by_role("img", name="各期因子权重")).to_be_visible()
        assert not errors, errors
