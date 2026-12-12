"""Exercise the draft boundary through Chromium, HTTP and isolated PostgreSQL."""

from __future__ import annotations

import json
import os
from threading import Event

import pytest
from playwright.sync_api import expect
from sqlalchemy import func, select
from test_formula_library_browser import activate, button, fit, queued, screen, serve
from test_formula_library_browser import browser as browser
from test_formula_library_browser import engine as engine
from test_formula_library_browser import formula_sample_id as formula_sample_id
from test_formula_library_browser import library as library

from finance_quant.application import alpha_search_queue
from finance_quant.application.monthly_weights_sample import SNAPSHOT_LEAF
from finance_quant.data.managed import atomic_json
from finance_quant.persistence.schema import formula_revision, research_run, research_task
from support.formula_inference import MEAN_FORMULA, MEAN_IDEA, RETURN_FORMULA, RETURN_IDEA, ModelReply, inference_server
from support.monthly_weights_fixture import create_fixture

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL")
FORMULAS = "/api/v1/formulas"
FROM_TEXT = "/factor-build/from-text"


def test_independent_training_and_factor_research_have_separate_submissions(
    engine, library, tmp_path, browser, monkeypatch
):
    client, *_ = library
    data, _ = create_fixture(tmp_path / "independent-alpha")
    monkeypatch.setattr(
        alpha_search_queue,
        "transformer_binding",
        lambda device: {"device": device, "engine": "browser-test-model"} if device == "cpu" else None,
    )
    saved = client.post(
        FORMULAS,
        json={"name": "因子库种子", "expression": "lag(close, 2)"},
        headers={"Idempotency-Key": "browser-independent-seed"},
    )
    assert saved.status_code == 201
    with (
        inference_server({MEAN_IDEA: ModelReply.draft("rolling_mean(close, 3)")}) as (inference, received),
        serve(engine, tmp_path, data_root=data, formula_inference=inference) as origin,
        browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True) as context,
    ):
        page = context.new_page()
        page.goto(origin + "/factor-build/generate?mode=training")
        expect(page).to_have_url(origin + "/factor-research/models/new")
        expect(page.get_by_role("heading", name="新建 Transformer 训练")).to_be_visible()
        expect(page.get_by_text("大模型生成种子")).to_have_count(0)
        expect(page.get_by_role("combobox", name="行情数据集")).to_have_attribute(
            "autocomplete", "off"
        )
        page.get_by_role("spinbutton", name="每批抽样公式数").fill("16")
        page.get_by_role("spinbutton", name="每档每折更新次数").fill("2")
        with page.expect_response(
            lambda reply: reply.url.endswith(FORMULAS + "/alpha-models") and reply.request.method == "POST"
        ) as independent:
            button(page, "开始训练").click()
        assert independent.value.status == 202, independent.value.text()
        training_task = independent.value.json()
        assert training_task["request"]["formula_action"] == "alpha_model_training"
        assert training_task["request"]["parameters"]["seeds"] == []
        expect(page).to_have_url(origin + "/factor-research/models/" + training_task["id"])
        expect(page.get_by_text("训练任务", exact=True)).to_be_visible()

        page.goto(origin + "/factor-build/generate?mode=mutation")
        expect(page).to_have_url(origin + "/factor-research/new")
        expect(page.get_by_role("heading", name="新建筛选")).to_be_visible()
        library_search = page.get_by_role("combobox", name="从公式库挑选种子")
        expect(library_search).to_have_attribute("autocomplete", "off")
        expect(page.get_by_role("textbox", name="种子公式（每行一条）")).to_have_attribute("autocomplete", "off")
        library_search.click()
        page.get_by_text("因子库种子 · v1", exact=True).click()
        button(page, "加入所选公式").click()
        disclosure = page.locator("summary", has_text="大模型生成种子")
        expect(disclosure.locator("svg")).to_be_visible()
        idea = page.get_by_role("textbox", name="研究想法", exact=True)
        expect(idea).not_to_be_visible()
        disclosure.press("Enter")
        expect(idea).to_be_visible()
        expect(idea).to_have_attribute("autocomplete", "off")
        idea.fill(MEAN_IDEA)
        disclosure.press("Space")
        expect(idea).not_to_be_visible()
        disclosure.press("Enter")
        expect(idea).to_have_value(MEAN_IDEA)
        button(page, "生成草稿").click()
        button(page, "将草稿加入种子").click()
        assert len(received) == 1
        with page.expect_response(
            lambda reply: reply.url.endswith(FORMULAS + "/alpha-search") and reply.request.method == "POST"
        ) as research:
            button(page, "开始筛选").click()
        assert research.value.status == 202, research.value.text()
        body = research.value.request.post_data_json
        assert body["mode"] == "mutation"
        assert body["seeds"] == [saved.json()["expression"], "rolling_mean(close, 3)"]
        assert "training" not in body
        task_id = research.value.json()["id"]
        url = origin + "/factor-research/runs/" + task_id
        expect(page).to_have_url(url)
        page.goto(origin + "/factor-build/generate?mode=mutation&task=" + task_id)
        expect(page).to_have_url(url)
        page.goto(origin + "/factor-research")
        row = page.get_by_role("region", name="筛选任务列表").get_by_role("link", name="公式变异 · " + task_id[-8:])
        expect(row).to_have_attribute("href", "/factor-research/runs/" + task_id)
        expect(page.get_by_role("region", name="筛选任务列表").get_by_role("link")).to_have_count(1)


@pytest.mark.parametrize("is_synthetic", (True, False), ids=("synthetic", "historical"))
def test_transformer_submission_keeps_device_budget_and_both_seed_sources(
    engine, library, tmp_path, browser, monkeypatch, is_synthetic
):
    client, *_ = library
    data, _ = create_fixture(tmp_path / "alpha-market")
    snapshot_id = "monthly-weights-fixture-baseline"
    if not is_synthetic:
        snapshot_id = "historical-a-share-fixture"
        manifest_path = data / SNAPSHOT_LEAF / "manifest.json"
        manifest = json.loads(manifest_path.read_bytes())
        manifest.update(id=snapshot_id, is_synthetic=False, source="third_party_tushare_compatible")
        atomic_json(manifest_path, manifest)
    # Make the form portable without replacing option discovery, validation, or task persistence.
    monkeypatch.setattr(
        alpha_search_queue, "transformer_binding", lambda device: {"device": device, "engine": "browser-test-model"}
    )
    saved = client.post(
        FORMULAS,
        json={"name": "库中滞后因子", "expression": ["lag", ["field", "close"], 2]},
        headers={"Idempotency-Key": "browser-transformer-seed"},
    )
    assert saved.status_code == 201, saved.text
    with (
        inference_server({MEAN_IDEA: ModelReply.draft("rolling_mean(close, 3)", "lower")}) as (inference, received),
        serve(engine, tmp_path, data_root=data, formula_inference=inference) as origin,
        browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True) as context,
    ):
        page = context.new_page()
        endpoint = FORMULAS + "/alpha-search"
        page.goto(origin + "/factor-build/generate?mode=transformer")
        batch = page.get_by_role("spinbutton", name="每批抽样公式数")
        updates = page.get_by_role("spinbutton", name="每档每折更新次数")
        expect(batch).to_have_value("1024")
        expect(updates).to_have_value("400")
        historic_notice = page.get_by_text("历史行情可用时点未认证", exact=True)
        if is_synthetic:
            expect(historic_notice).to_have_count(0)
        else:
            expect(historic_notice).to_be_visible()
        expect(page.get_by_role("radio", name="CPU")).to_be_checked()
        page.get_by_text("GPU", exact=True).click()
        expect(page.get_by_role("radio", name="GPU")).to_be_checked()
        batch.fill("32")
        updates.fill("2")

        page.get_by_role("combobox", name="从公式库挑选种子").click()
        page.get_by_text("库中滞后因子 · v1", exact=True).click()
        button(page, "加入所选公式").click()
        page.get_by_text("大模型生成种子", exact=True).click()
        page.get_by_role("textbox", name="研究想法", exact=True).fill(MEAN_IDEA)
        button(page, "生成草稿").click()
        button(page, "将草稿加入种子").click()
        assert len(received) == 1
        expect(page.get_by_text("种子 2 条", exact=False)).to_be_visible()

        with page.expect_response(
            lambda reply: reply.url.endswith(endpoint) and reply.request.method == "POST"
        ) as sent:
            button(page, "开始筛选").click()
        assert sent.value.status == 202, sent.value.text()
        body = sent.value.request.post_data_json
        assert sent.value.request.header_value("idempotency-key")
        assert body["mode"] == "transformer" and body["device"] == "cuda"
        assert body["training"] == {"batch_size": 32, "updates_per_fold": 2}
        assert body["seeds"] == [saved.json()["expression"], MEAN_FORMULA]
        assert "close" in body["fields"] and body["snapshot_id"] == snapshot_id
        task_id = sent.value.json()["id"]
        persisted = client.get(f"{endpoint}/{task_id}")
        assert persisted.status_code == 200, persisted.text
        state = persisted.json()
        assert state["task"]["status"] == "queued"
        assert state["plan"] == body
        assert state["bindings"]["seeds"] == body["seeds"]
        assert state["bindings"]["certification"] == ("synthetic" if is_synthetic else "unverified")
        assert state["bindings"]["model"]["device"] == "cuda"
        assert state["bindings"]["training"] == body["training"]
        page.get_by_text("冻结计划", exact=True).click()
        expect(page.get_by_text("GPU · 每折 32 条／批 × 2 次")).to_be_visible()


def storage_counts(engine):
    with engine.connect() as connection:
        return tuple(
            connection.scalar(select(func.count()).select_from(table))
            for table in (
                formula_revision,
                research_run,
                research_task,
            )
        )


@pytest.mark.parametrize("width", (1440, 1366, 1024, 390, 320))
def test_research_idea_to_editable_formula(engine, library, tmp_path, browser, width):
    client, _, _, execute, _ = library
    mobile = width <= 390
    use_mean = width in (1366, 320)
    idea, expression = (MEAN_IDEA, MEAN_FORMULA) if use_mean else (RETURN_IDEA, RETURN_FORMULA)
    reply = ModelReply.draft("rolling_mean(close, 3)", "lower") if use_mean else ModelReply.draft(RETURN_FORMULA)
    with (
        inference_server({idea: reply}) as (inference, received),
        serve(engine, tmp_path, data_root=tmp_path / "data", formula_inference=inference) as origin,
        browser.new_context(
            viewport={"width": width, "height": 800 if mobile else 900},
            is_mobile=mobile,
            has_touch=mobile,
            color_scheme="dark" if width == 320 else "light",
        ) as context,
    ):
        page = context.new_page()
        page.goto(origin)
        if mobile:
            page.get_by_role("button", name="打开导航").tap()
            menu = page.get_by_role("dialog", name="量化研究台")
        else:
            menu = page.locator(".app-sider")
        library_link = menu.get_by_role("link", name="公式库", exact=True)
        entry_link = menu.get_by_role("link", name="文字转因子", exact=True)
        expect(entry_link).to_be_visible()
        if mobile:
            assert entry_link.bounding_box()["height"] >= 44
            screen(page, f"factor-nav-{width}", full_page=False)
            entry_link.tap()
        else:
            library_link.focus()
            page.keyboard.press("Tab")
            expect(entry_link).to_be_focused()
            page.keyboard.press("Enter")
        expect(page).to_have_url(origin + FROM_TEXT)
        title = page.get_by_role("heading", name="文字转因子", exact=True)
        expect(title).to_be_focused()
        if mobile:
            expect(menu).not_to_be_visible()
            page.get_by_role("button", name="打开导航").tap()
        expect(entry_link).to_have_attribute("aria-current", "page")
        if mobile:
            page.keyboard.press("Escape")
            expect(menu).not_to_be_visible()
        assert page.reload().status == 200
        expect(title).to_be_visible()
        page.get_by_role("textbox", name="研究想法", exact=True).fill(idea)
        activate(page, button(page, "生成草稿"), mobile)
        panel = page.locator(".formula-draft-review")
        expect(panel.get_by_text(expression, exact=True)).to_be_visible()
        expect(panel.get_by_text("2 个交易日", exact=True)).to_be_visible()
        expect(panel.get_by_text("越低越优先，公式已取负" if use_mean else "越高越优先")).to_be_visible()
        expect(panel.get_by_text("滚动均值 3 日" if use_mean else "滞后 2 日")).to_be_visible()
        expect(panel.get_by_text("close" if use_mean else "adj_factor、close", exact=True)).to_be_visible()
        formula = page.get_by_role("textbox", name="表达式", exact=True)
        expect(formula).to_have_value("")
        assert client.get(FORMULAS).json() == {"items": []}
        assert storage_counts(engine) == (0, 0, 0)
        fit(page)
        screen(page, f"idea-draft-{width}")
        if mobile:
            for target in (
                button(page, "生成草稿"),
                button(page, "使用此草稿"),
            ):
                assert target.bounding_box()["height"] >= 44
        activate(page, button(page, "使用此草稿"), mobile)
        expect(formula).to_have_value(expression)
        expect(formula).to_be_focused()
        assert storage_counts(engine) == (0, 0, 0)

        if width == 1366:
            page.goto(origin + "/formulas")
            expect(page.get_by_text("保存后，公式会出现在这里。", exact=True)).to_be_visible()
            assert storage_counts(engine) == (0, 0, 0)
            return

        # Verify the editable, accepted expression reaches the exact same worker as a handwritten one.
        edited = f"({expression}) + 0"
        formula.fill(edited)
        request = queued(page, lambda: activate(page, button(page, "试算"), mobile), FORMULAS + "/preview")
        preview = execute(request)["formula_preview"]
        expect(page.locator(".formula-preview li")).to_have_count(15)
        manual = client.post(FORMULAS + "/validate", json={"expression": edited}).json()
        assert preview["formula_id"] == manual["formula_id"]
        assert storage_counts(engine) == (0, 0, 1)
        fit(page)

        page.get_by_role("textbox", name="公式名称", exact=True).fill("研究想法示例")
        activate(page, button(page, "保存公式"), mobile)
        expect(page.get_by_text("模型草稿", exact=True)).to_be_visible()
        latest = client.get(FORMULAS).json()["items"][0]
        assert latest["source"] == "model" and latest["expression"] == edited
        assert storage_counts(engine) == (1, 0, 1)
        [inference_request] = received
        assert inference_request["body"]["messages"][1] == {"role": "user", "content": idea}

        if width == 1440:
            page.get_by_role("spinbutton", name="持股数").fill("1")
            entry = latest["id"]
            task = queued(page, lambda: activate(page, button(page, "运行研究"), False), f"{FORMULAS}/{entry}/run")
            historical = execute(task)
            expect(page.get_by_role("link", name="查看回测")).to_be_visible()
            formula.fill("rolling_mean(close, 2)")
            activate(page, button(page, "保存修改"), False)
            expect(page.get_by_text("第 2 版", exact=True).first).to_be_visible()
            activate(page, button(page, "删除公式"), False)
            dialog = page.get_by_role("dialog", name="删除公式")
            dialog.get_by_role("button", name="确认删除", exact=True).press("Enter")
            expect(page.get_by_text("此公式已移出可选列表", exact=True)).to_be_visible()
            assert client.get(FORMULAS).json() == {"items": []}
            versions = client.get(f"{FORMULAS}/{entry}").json()["versions"]
            assert [entry["revision"] for entry in versions] == [3, 2, 1]
            assert versions[-1]["source"] == "model" and versions[-1]["expression"] == edited
            page.goto(origin + f"/evaluations/{historical['evaluation_run_id']}")
            replay = queued(page, lambda: activate(page, button(page, "按冻结输入重放"), False), FORMULAS + "/replay")
            assert execute(replay) == historical


def test_late_response_and_clarification_leave_editor_intact(engine, library, tmp_path, browser):
    release = Event()
    ambiguous = "用最近的收益。"
    refused = "无法处理的示例输入。"
    replies = {
        RETURN_IDEA: ModelReply.draft(RETURN_FORMULA, gate=release),
        ambiguous: ModelReply.clarify("请明确回看几个交易日。"),
        refused: ModelReply(refusal="provider fixture"),
    }
    with (
        inference_server(replies) as (model, _),
        serve(engine, tmp_path, data_root=tmp_path / "data", formula_inference=model) as origin,
        browser.new_context(viewport={"width": 320, "height": 800}) as context,
    ):
        page = context.new_page()
        # Simulate a transport that delivers a delayed response even after browser cancellation.
        page.add_init_script("""const originalFetch = window.fetch;
          window.fetch = (url, options) => originalFetch(url,
            url === '/api/v1/formulas/draft' ? {...options, signal: undefined} : options);""")
        page.goto(origin + FROM_TEXT)
        description = page.get_by_role("textbox", name="研究想法", exact=True)
        description.fill(RETURN_IDEA)
        generate = button(page, "生成草稿")
        activate(page, generate, False)
        expect(page.get_by_text("正在生成草稿…", exact=True)).to_be_visible()
        formula = page.get_by_role("textbox", name="表达式", exact=True)
        formula.fill("close / open - 1")
        expect(button(page, "停止等待")).to_have_count(0)
        with page.expect_response(lambda response: response.url.endswith("/formulas/draft")) as late:
            release.set()
        assert late.value.finished() is None
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        expect(formula).to_have_value("close / open - 1")
        expect(button(page, "使用此草稿")).to_have_count(0)

        release.clear()
        generate.press("Enter")
        expect(button(page, "停止等待")).to_be_visible()
        button(page, "停止等待").press("Enter")
        expect(generate).to_be_focused()
        with page.expect_response(lambda response: response.url.endswith("/formulas/draft")) as stopped:
            release.set()
        assert stopped.value.finished() is None
        expect(formula).to_have_value("close / open - 1")
        expect(button(page, "使用此草稿")).to_have_count(0)

        release.clear()
        generate.press("Enter")
        expect(button(page, "停止等待")).to_be_visible()
        page.get_by_role("button", name="打开导航").click()
        page.get_by_role("link", name="公式库", exact=True).click()
        expect(page).to_have_url(origin + "/formulas")
        with page.expect_response(lambda response: response.url.endswith("/formulas/draft")) as left:
            release.set()
        assert left.value.finished() is None
        page.go_back()
        expect(description).to_have_value(RETURN_IDEA)
        expect(formula).to_have_value("close / open - 1")
        expect(button(page, "使用此草稿")).to_have_count(0)

        description.fill(ambiguous)
        activate(page, generate, False)
        expect(page.get_by_text("请明确回看几个交易日。", exact=True)).to_be_visible()
        expect(formula).to_have_value("close / open - 1")
        expect(button(page, "使用此草稿")).to_have_count(0)
        assert storage_counts(engine) == (0, 0, 0)
        fit(page)
        screen(page, "idea-clarification-320")

        description.fill(refused)
        activate(page, generate, False)
        expect(page.get_by_text("模型拒绝了这段描述。", exact=False)).to_be_visible()
        expect(formula).to_have_value("close / open - 1")
        expect(button(page, "使用此草稿")).to_have_count(0)
        assert storage_counts(engine) == (0, 0, 0)
        fit(page)


def test_recheck_and_retry_are_explicit(engine, library, tmp_path, browser):
    replies = {RETURN_IDEA: ModelReply(status=503)}
    with (
        inference_server(replies) as (model, received),
        serve(engine, tmp_path, data_root=tmp_path / "data", formula_inference=model) as origin,
        browser.new_context(viewport={"width": 390, "height": 800}) as context,
    ):
        page = context.new_page()
        # Simulate the capability change while using the real HTTP endpoint and model after recheck.
        page.route(f"**{FORMULAS}/draft/status", lambda route: route.fulfill(json={"available": False}), times=1)
        page.goto(origin + FROM_TEXT)
        description = page.get_by_role("textbox", name="研究想法")
        description.fill(RETURN_IDEA)
        button(page, "重新检查配置").press("Enter")
        generate = button(page, "生成草稿")
        expect(generate).to_be_enabled()
        expect(description).to_have_value(RETURN_IDEA)
        assert received == []
        with page.expect_response(lambda response: response.url.endswith(FORMULAS + "/draft")) as failed:
            generate.press("Enter")
        assert failed.value.status == 502
        assert len(received) == 1
        expect(page.get_by_text("模型服务返回错误。", exact=False)).to_be_visible()
        expect(page.get_by_role("link", name="手写公式", exact=True)).to_be_visible()
        expect(description).to_have_value(RETURN_IDEA)
        replies[RETURN_IDEA] = ModelReply.draft(RETURN_FORMULA)
        retry = button(page, "重试生成草稿")
        expect(retry).to_be_enabled()
        with page.expect_response(lambda response: response.url.endswith(FORMULAS + "/draft")) as retried:
            retry.press("Enter")
        assert retried.value.status == 200
        expect(page.get_by_text("草稿已生成", exact=True)).to_be_visible()
        assert len(received) == 2
        assert storage_counts(engine) == (0, 0, 0)


def hold_next_status(page, status_path):
    waiting = []
    page.route(f"**{status_path}", lambda route: waiting.append(route), times=1)
    return waiting


@pytest.mark.parametrize("width", (1440, 1366, 1024, 390, 320))
def test_recheck_recovery_respects_current_focus(engine, tmp_path, browser, width):
    status_path = FORMULAS + "/draft/status"
    with (
        inference_server({}) as (model, received),
        serve(engine, tmp_path, data_root=tmp_path / "data", formula_inference=model) as origin,
    ):
        for focus_target in ("recheck", "expression", "handwrite"):
            with browser.new_context(viewport={"width": width, "height": 800}) as context:
                page = context.new_page()
                page.route(f"**{status_path}", lambda route: route.fulfill(json={"available": False}), times=1)
                page.goto(origin + FROM_TEXT)
                description = page.get_by_role("textbox", name="研究想法")
                description.fill(RETURN_IDEA)
                recheck = button(page, "重新检查配置")
                expect(recheck).to_be_enabled()
                waiting = hold_next_status(page, status_path)
                with page.expect_request(lambda request: request.url.endswith(status_path)):
                    recheck.press("Enter")
                generate = button(page, "生成草稿")
                if focus_target == "expression":
                    target = page.get_by_role("textbox", name="表达式", exact=True)
                elif focus_target == "handwrite":
                    target = page.get_by_role("link", name="手写公式", exact=True)
                else:
                    target = generate
                    expect(recheck).to_be_visible()
                if focus_target != "recheck":
                    target.focus()
                    expect(target).to_be_focused()
                assert len(waiting) == 1
                with page.expect_response(lambda response: response.url.endswith(status_path)) as recovery:
                    waiting[0].continue_()
                assert recovery.value.json() == {"available": True}
                expect(generate).to_be_enabled()
                expect(target).to_be_focused()
                expect(page.get_by_text("推理配置已恢复，可以生成草稿。", exact=True)).to_be_visible()
                expect(description).to_have_value(RETURN_IDEA)
                if focus_target == "recheck":
                    screen(page, f"idea-configuration-recovered-{width}")
        assert received == []


def test_unconfigured_model_keeps_handwriting_available(engine, library, tmp_path, browser):
    with serve(engine, tmp_path, data_root=tmp_path / "data") as origin:
        page = browser.new_page(viewport={"width": 390, "height": 800})
        try:
            assert page.goto(origin + FROM_TEXT).status == 200
            description = page.get_by_role("textbox", name="研究想法")
            description.fill(MEAN_IDEA)
            expect(page.get_by_text("当前未配置推理服务。", exact=False)).to_be_visible()
            recheck = button(page, "重新检查配置")
            status_url = f"**{FORMULAS}/draft/status"
            page.route(status_url, lambda route: route.fulfill(status=503), times=1)
            expect(recheck).to_be_enabled()
            with page.expect_response(lambda response: response.url.endswith(FORMULAS + "/draft/status")) as failed:
                recheck.press("Enter")
            assert failed.value.status == 503
            expect(page.get_by_text("暂时无法确认推理配置", exact=False)).to_be_visible()
            expect(description).to_have_value(MEAN_IDEA)
            expect(recheck).to_be_enabled()
            with page.expect_response(lambda response: response.url.endswith(FORMULAS + "/draft/status")) as repeated:
                recheck.press("Enter")
            assert repeated.value.status == 200
            expect(page.get_by_text("当前未配置推理服务。", exact=False)).to_be_visible()
            expect(description).to_have_value(MEAN_IDEA)
            fit(page)
            screen(page, "idea-unconfigured-390")
            page.get_by_role("link", name="手写公式", exact=True).press("Enter")
            expect(page).to_have_url(origin + "/formulas")
            expect(page.get_by_role("heading", name="公式库", exact=True)).to_be_focused()
            button(page, "手写公式").press("Enter")
            expect(page.get_by_role("textbox", name="表达式", exact=True)).to_be_focused()
            page.get_by_role("textbox", name="表达式", exact=True).fill("close")
            name = page.get_by_role("textbox", name="公式名称", exact=True)
            name.fill("保留的手写公式")
            button(page, "校验表达式").press("Enter")
            expect(page.get_by_text("表达式校验通过", exact=True)).to_be_visible()
            page.get_by_role("link", name="文字转因子", exact=True).press("Enter")
            expect(description).to_have_value(MEAN_IDEA)
            expression = page.get_by_role("textbox", name="表达式", exact=True)
            expect(expression).to_have_value("close")
            expect(name).to_have_value("保留的手写公式")
            page.go_back()
            expect(page).to_have_url(origin + "/formulas")
            expect(expression).to_have_value("close")
            page.go_forward()
            expect(description).to_have_value(MEAN_IDEA)
            expect(expression).to_have_value("close")
            for path in (FROM_TEXT + "/unknown", "/factor-build/unknown", "/api/v1/unknown", "/assets/missing.js"):
                assert page.request.get(origin + path).status == 404
            assert storage_counts(engine) == (0, 0, 0)
        finally:
            page.close()
