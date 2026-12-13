"""Local browser acceptance for the formula library with real HTTP and PostgreSQL."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tests" / "integration")]

from test_dynamic_experiments import pool  # noqa: E402
from test_formula_library_postgres import ORIGINAL, URL, post, ready  # noqa: E402
from test_formula_library_postgres import library as library  # noqa: E402
from test_forward_registration_browser import activate, screen, serve  # noqa: E402
from test_forward_registration_browser import browser as browser  # noqa: E402
from test_mixed_research_postgres import FORMULA, publish_four_stocks, submit  # noqa: E402
from test_mixed_research_postgres import mixed as mixed  # noqa: E402
from test_postgres_runtime import engine as engine  # noqa: E402

from finance_quant.persistence.maintenance import write_gate  # noqa: E402

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL")


@pytest.fixture
def formula_sample_id():
    return "market-" + "0123456789abcdef" * 4


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def first_revision_option(page, mobile):
    version = page.get_by_role("combobox", name="保存版本")
    if mobile:
        activate(page, page.locator(".formula-select").filter(has=version), mobile)
    else:
        version.click()
    expect(version).to_have_attribute("aria-expanded", "true")
    old = page.get_by_role("option", name="第 1 版", exact=True)
    expect(old).to_be_visible()
    expect(old).to_have_attribute("aria-selected", "false")
    # Resolve the touch target at tap time, after the popup has settled.
    return old


def fit(page):
    geometry = page.evaluate("""() => {
        const {clientWidth, scrollWidth} = document.documentElement;
        return {clientWidth, scrollWidth, overflow: [...document.querySelectorAll('.formula-workspace *')]
            .filter(node => node.getBoundingClientRect().right > clientWidth + 1)
            .slice(0, 8)
            .map(node => [node.tagName, node.className, node.getBoundingClientRect().right])};
    }""")
    assert geometry["scrollWidth"] <= geometry["clientWidth"] + 1, geometry
    assert page.evaluate("""[...document.querySelectorAll('.formula-workspace .ant-card')]
        .every(card => card.scrollWidth <= card.clientWidth + 1)""")
    return geometry


def queued(page, action, path):
    with page.expect_response(lambda reply: reply.request.method == "POST" and reply.url.endswith(path)) as response:
        action()
    assert response.value.status == 202, response.value.text()
    return response.value.json()["id"]


@pytest.mark.parametrize("width", (1440, 320))
@pytest.mark.parametrize("theme", ("light", "dark"))
def test_formula_syntax_reference_inserts_at_selection(engine, library, tmp_path, browser, width, theme):
    mobile = width == 320
    with (
        serve(engine, tmp_path, data_root=tmp_path / "data") as origin,
        browser.new_context(
            viewport={"width": width, "height": 800},
            is_mobile=mobile,
            has_touch=mobile,
            color_scheme=theme,
        ) as context,
    ):
        page = context.new_page()
        page.set_default_timeout(8000)
        syntax_path = URL + "/syntax"
        if width == 1440 and theme == "light":
            page.route("**" + syntax_path, lambda route: route.fulfill(status=503, json={"detail": "目录暂不可用"}))
        page.goto(origin + "/formulas")
        reference = page.locator(".formula-syntax-reference")
        disclosure = reference.locator("summary")
        expression = page.get_by_role("textbox", name="表达式", exact=True)
        close = reference.get_by_role("button", name="close", exact=True)
        expect(close).not_to_be_visible()
        expression.fill("12 + 34")
        expression.evaluate("(field) => field.setSelectionRange(5, 7)")
        if mobile:
            disclosure.tap()
        else:
            expression.press("Tab")
            expect(disclosure).to_be_focused()
            disclosure.press("Enter")
        if width == 1440 and theme == "light":
            expect(reference.get_by_text("目录暂不可用")).to_be_visible()
            expect(expression).to_have_value("12 + 34")
            page.unroute("**" + syntax_path)
            with page.expect_response(lambda response: response.url.endswith(syntax_path)) as response:
                reference.get_by_role("button", name=re.compile(r"^重\s*试$")).click()
            assert response.value.status == 200
        expect(close).to_be_visible()
        fit(page)
        if mobile:
            assert disclosure.bounding_box()["height"] >= 44
            for item in reference.get_by_role("button").all():
                assert item.bounding_box()["height"] >= 44
        screen(page, f"formula-syntax-{width}-{theme}")

        if mobile:
            close.tap()
        else:
            close.press("Enter")
        expect(expression).to_have_value("12 + close")
        expect(expression).to_be_focused()
        assert expression.evaluate("(field) => [field.selectionStart, field.selectionEnd]") == [10, 10]

        activate(page, button(page, "校验表达式"), mobile)
        expect(page.get_by_text("表达式校验通过", exact=True)).to_be_visible()
        expression.focus()
        expression.evaluate("(field) => field.setSelectionRange(0, 2)")
        template = reference.get_by_role("button", name="lag(表达式, 窗口)", exact=True)
        activate(page, template, mobile)
        expect(expression).to_have_value("lag() + close")
        expect(expression).to_be_focused()
        expect(page.get_by_text("表达式校验通过", exact=True)).to_have_count(0)
        assert expression.evaluate("(field) => [field.selectionStart, field.selectionEnd]") == [4, 4]
        expression.press("v")
        expect(expression).to_have_value("lag(v) + close")

        expression.evaluate("(field) => field.select()")
        example = reference.get_by_role("button", name="rolling_mean(volume, 20)", exact=True)
        activate(page, example, mobile)
        expect(expression).to_have_value("rolling_mean(volume, 20)")
        expect(expression).to_be_focused()
        expression.press("Tab")
        expect(disclosure).to_be_focused()
        expect(expression).to_have_value("rolling_mean(volume, 20)")

        expression.fill("open +  + low")
        expression.evaluate("(field) => field.setSelectionRange(7, 7)")
        activate(page, close, mobile)
        expect(expression).to_have_value("open + close + low")
        expect(expression).to_be_focused()
        assert expression.evaluate("(field) => [field.selectionStart, field.selectionEnd]") == [12, 12]


@pytest.mark.parametrize("width", (1440, 1366, 1024, 390, 320))
def test_formula_library_primary_paths(engine, library, tmp_path, browser, width):
    client, _, _, execute, _ = library
    mobile = width <= 390
    height = 800 if mobile else 900
    with (
        serve(engine, tmp_path, data_root=tmp_path / "data") as origin,
        browser.new_context(
            viewport={"width": width, "height": height},
            is_mobile=mobile,
            has_touch=mobile,
            reduced_motion="reduce",
            color_scheme="dark" if width == 320 else "light",
        ) as context,
    ):
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(8000)
        page.goto(origin + "/research/new")
        link = page.get_by_role("link", name="使用已保存公式", exact=True)
        expect(link).to_be_visible()
        if mobile:
            link.tap()
        else:
            activate(page, link, False)
        expect(page).to_have_url(origin + "/formulas")
        expression = page.get_by_role("textbox", name="表达式", exact=True)
        name = page.get_by_role("textbox", name="公式名称", exact=True)
        name.fill(ORIGINAL["name"] * (4 if width == 320 else 1))
        expression.fill("lag(close, -1)")
        activate(page, button(page, "校验表达式"), mobile)
        expect(page.get_by_text("negative lag would reference future data", exact=False)).to_be_visible()
        expression.fill(ORIGINAL["expression"])
        assert not errors, errors
        activate(page, button(page, "校验表达式"), mobile)
        expect(page.get_by_text("表达式校验通过", exact=True)).to_be_visible()
        expect(button(page, "试算")).to_be_enabled()
        fit(page)
        screen(page, f"draft-{width}")

        if width == 1440:
            with write_gate(engine, exclusive=True):
                activate(page, button(page, "试算"), False)
                expect(page.get_by_text("数据维护期间暂停写入", exact=False)).to_be_visible()
                expect(expression).to_have_value(ORIGINAL["expression"])
        preview = queued(page, lambda: activate(page, button(page, "试算"), mobile), URL + "/preview")
        result = execute(preview)["formula_preview"]
        assert len(result["rows"]) == 15
        expect(page.get_by_text("最近五个交易日", exact=False)).to_be_visible()
        expect(page.get_by_text(result["data_version"], exact=True)).to_be_visible()
        assert client.get(URL).json() == {"items": []}
        assert page.locator(".formula-preview li").count() == 15
        geometry = fit(page)
        print(f"Preview viewport {geometry['clientWidth']}px, scroll width {geometry['scrollWidth']}px")
        screen(page, f"preview-{width}")

        keys = []
        if width == 1440:

            def lose_first_save(route):
                if route.request.method != "POST":
                    return route.continue_()
                keys.append(route.request.headers["idempotency-key"])
                if len(keys) == 1:
                    assert route.fetch().status == 201
                    route.abort()
                else:
                    route.continue_()

            page.route(f"**{URL}", lose_first_save)
            button(page, "保存公式").click()
            expect(page.get_by_text("无法连接后端服务", exact=False)).to_be_visible()
            expect(expression).to_have_value(ORIGINAL["expression"])
        activate(page, button(page, "保存公式"), mobile)
        page.wait_for_url("**/formulas/saved-formula-*")
        expect(page.get_by_role("combobox", name="保存版本")).to_be_visible()
        active = client.get(URL).json()["items"]
        assert len(active) == 1 and active[0]["revision"] == 1
        if keys:
            assert len(keys) == 2 and keys[0] == keys[1]
        entry = active[0]["id"]
        saved_url = origin + f"/formulas/{entry}"
        expect(expression).to_have_value(ORIGINAL["expression"])
        expect(button(page, "保存修改")).to_be_disabled()
        expect(button(page, "运行研究")).to_be_enabled()

        historic = None
        if width == 1440:
            page.get_by_role("spinbutton", name="持股数").fill("1")
            task = queued(page, lambda: activate(page, button(page, "运行研究"), False), f"{URL}/{entry}/run")
            historic = execute(task)
            expect(page.get_by_role("link", name="查看回测")).to_be_visible()
        expression.fill("rolling_mean(close, 2)")
        activate(page, button(page, "保存修改"), mobile)
        expect(page.locator(".formula-version-row").get_by_text("第 2 版", exact=True)).to_be_visible()
        versions = client.get(f"{URL}/{entry}").json()["versions"]
        assert [version["revision"] for version in versions] == [2, 1]
        assert versions[0]["formula_id"] != versions[1]["formula_id"]
        old_version = first_revision_option(page, mobile)
        if mobile:
            old_version.tap()
        else:
            old_version.click()
        expect(page).to_have_url(saved_url + "?revision=1")
        expect(expression).to_have_value(ORIGINAL["expression"])
        expect(button(page, "保存修改")).to_have_count(0)
        assert page.reload().status == 200
        expect(expression).to_have_value(ORIGINAL["expression"])
        page.goto(saved_url)

        # The latest revision and its samples load independently. Enabling preview
        # between Shift+Tab and Tab would change the preceding keyboard stop.
        expect(expression).to_have_value("rolling_mean(close, 2)")
        expect(button(page, "试算")).to_be_enabled()
        expect(button(page, "保存修改")).to_be_disabled()
        activate(page, button(page, "删除公式"), mobile)
        dialog = page.get_by_role("dialog", name="删除公式")
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role("button", name="取消", exact=True)).to_be_focused()
        if mobile:
            dialog.get_by_role("button", name="取消", exact=True).tap()
        else:
            page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        expect(button(page, "删除公式")).to_be_focused()
        assert len(client.get(URL).json()["items"]) == 1
        activate(page, button(page, "删除公式"), mobile)
        expect(dialog).to_be_visible()
        expect(dialog.get_by_role("button", name="取消", exact=True)).to_be_focused()
        assert dialog.bounding_box()["width"] <= width
        screen(page, f"remove-confirm-{width}", full_page=False)
        confirm = dialog.get_by_role("button", name="确认删除", exact=True)
        contrast = confirm.evaluate(r"""button => {
            const style = getComputedStyle(button);
            const luminance = color => color.match(/\d+/g).slice(0, 3)
                .map(Number).map(value => value / 255)
                .map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
                .reduce((sum, c, index) => sum + c * [0.2126, 0.7152, 0.0722][index], 0);
            const values = [luminance(style.color), luminance(style.backgroundColor)].sort((a, b) => a - b);
            return (values[1] + 0.05) / (values[0] + 0.05);
        }""")
        assert contrast >= 4.5, contrast
        print(f"{width}px removal confirmation text contrast {contrast:.2f}:1")
        if mobile:
            assert confirm.bounding_box()["height"] >= 44
            assert dialog.get_by_role("button", name="取消", exact=True).bounding_box()["height"] >= 44
        confirm.tap() if mobile else confirm.click()
        expect(page.get_by_text("此公式已移出可选列表", exact=True)).to_be_visible()
        assert client.get(URL).json() == {"items": []}
        fit(page)
        screen(page, f"removed-{width}")

        if historic:
            page.goto(origin + f"/backtests/{historic['backtest_run_id']}")
            expect(page.get_by_role("link", name=f"{ORIGINAL['name']}（第 1 版）")).to_be_visible()
            page.goto(origin + f"/evaluations/{historic['evaluation_run_id']}")
            task = queued(page, lambda: button(page, "按冻结输入重放").click(), URL + "/replay")
            assert execute(task) == historic
            expect(page.get_by_text("公式研究重放", exact=True).first).to_be_visible()
        assert errors == []


@pytest.mark.parametrize("width", (1440, 390))
def test_formula_switch_while_edited_history_is_pending(engine, library, tmp_path, browser, width):
    mobile = width == 390
    client, *_ = library
    original = ready(post(client, "", ORIGINAL, "before-delayed-history"), 201)
    identifier = original["id"]
    with (
        serve(engine, tmp_path, data_root=tmp_path / "data") as origin,
        browser.new_context(
            viewport={"width": width, "height": 800 if mobile else 900},
            is_mobile=mobile,
            has_touch=mobile,
            reduced_motion="reduce",
        ) as context,
    ):
        page = context.new_page()
        page.set_default_timeout(8000)
        saved_url = f"{origin}/formulas/{identifier}"
        history_url = f"{origin}{URL}/{identifier}"
        page.goto(saved_url)
        expression = page.get_by_role("textbox", name="表达式", exact=True)
        expect(expression).to_have_value(ORIGINAL["expression"])
        # Reproduce the fast list / slow history order without mocking the saved revisions.
        pending = []
        page.route(history_url, lambda route: pending.append(route), times=1)
        expression.fill("rolling_mean(close, 2)")
        with page.expect_request(history_url):
            activate(page, button(page, "保存修改"), mobile)
        expect(page.locator(".formula-list").get_by_text("第 2 版", exact=True)).to_be_visible()
        expect(page.locator(".formula-version-row").get_by_text("第 2 版", exact=True)).to_be_visible()
        expect(button(page, "保存修改")).to_be_disabled()
        old = first_revision_option(page, mobile)
        with page.expect_response(history_url) as history:
            pending.pop().continue_()
        versions = history.value.json()["versions"]
        assert [row["revision"] for row in versions] == [2, 1]
        assert versions[0]["formula_id"] != original["formula_id"]
        if mobile:
            old.tap()
        else:
            old.click()
        expect(page).to_have_url(saved_url + "?revision=1")
        expect(expression).to_have_value(ORIGINAL["expression"])
        expect(button(page, "保存修改")).to_have_count(0)
        expect(page.get_by_role("link", name="研究档案")).to_have_attribute(
            "href", f"/formulas/{identifier}?revision=1&view=research"
        )


@pytest.mark.parametrize(("color", "pinned_latest"), (("light", False), ("dark", True)))
def test_formula_library_keyboard_focus_after_mutations(engine, library, tmp_path, browser, color, pinned_latest):
    with (
        serve(engine, tmp_path, data_root=tmp_path / "data") as origin,
        browser.new_context(viewport={"width": 320, "height": 800}, color_scheme=color) as context,
    ):
        page = context.new_page()
        page.goto(origin + "/formulas")
        page.get_by_role("textbox", name="公式名称").fill(ORIGINAL["name"])
        expression = page.get_by_role("textbox", name="表达式", exact=True)
        expression.fill(ORIGINAL["expression"])

        def focus_at(selector):
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            active = page.evaluate(
                """selector => document.activeElement.matches(selector)
                ? selector : document.activeElement.tagName""",
                selector,
            )
            print(f"Expected focus {selector}, observed {active}")
            return active == selector

        button(page, "保存公式").press("Enter")
        version = page.get_by_role("combobox", name="保存版本")
        expect(version).to_be_visible()
        saved = focus_at(".ant-card-head-title h2")

        expression.fill("rolling_mean(close, 2)")
        button(page, "保存修改").press("Enter")
        expect(page.locator(".formula-version-row").get_by_text("第 2 版", exact=True)).to_be_visible()
        edited = focus_at(".ant-card-head-title h2")

        version.press("Enter")
        expect(page.get_by_role("option", name="第 1 版")).to_be_visible()
        version.press("ArrowDown")
        version.press("Enter")
        expect(expression).to_have_value(ORIGINAL["expression"])
        switched = focus_at("#formula-version")

        version.press("Enter")
        expect(page.get_by_role("option", name="第 2 版")).to_be_visible()
        version.press("ArrowUp")
        version.press("Enter")
        expect(expression).to_have_value("rolling_mean(close, 2)")
        if not pinned_latest:
            page.goto(page.url.split("?")[0])
            expect(expression).to_have_value("rolling_mean(close, 2)")
        remove = button(page, "删除公式")
        remove.press("Enter")
        dialog = page.get_by_role("dialog", name="删除公式")
        expect(dialog.get_by_role("button", name="取消", exact=True)).to_be_focused()
        page.keyboard.press("Escape")
        expect(remove).to_be_focused()
        remove.press("Enter")
        expect(dialog.get_by_role("button", name="取消", exact=True)).to_be_focused()
        dialog.get_by_role("button", name="确认删除", exact=True).press("Enter")
        expect(dialog).to_have_count(0)
        expect(page.get_by_text("此公式已移出可选列表", exact=True)).to_be_visible()
        removed = focus_at("#formula-removed-title")
        screen(page, f"removed-focus-320-{color}", full_page=False)

        assert (saved, edited, switched, removed) == (True, True, True, True)


def test_formula_library_read_only_view(engine, library, tmp_path, browser):
    client, _, _, _, _ = library
    reply = client.post(URL, json=ORIGINAL, headers={"Idempotency-Key": "browser-read-only-fixture"})
    assert reply.status_code == 201
    entry = reply.json()["id"]
    with (
        serve(engine, tmp_path, data_root=tmp_path / "data") as origin,
        browser.new_context(viewport={"width": 390, "height": 800}, is_mobile=True, has_touch=True) as context,
    ):
        page = context.new_page()
        page.route("**/api/v1/health", lambda route: route.fulfill(json={"read_only": True}))
        page.goto(origin + f"/formulas/{entry}")
        expect(page.get_by_text("当前服务为只读", exact=True)).to_be_visible()
        expect(page.get_by_role("textbox", name="表达式", exact=True)).to_have_value(ORIGINAL["expression"])
        for label in ("试算", "保存修改", "删除公式", "运行研究"):
            expect(button(page, label)).to_be_disabled()
        expect(button(page, "校验表达式")).to_be_enabled()
        screen(page, "read-only-390")


@pytest.mark.parametrize(
    "mode, label, width", [("index_warehouse", "沪深300历史成分", 1440), ("market_warehouse", "全市场", 390)]
)
def test_saved_formula_enters_warehouse_research(engine, mixed, tmp_path, browser, mode, label, width):
    client, _, store, execute, _, source, _ = mixed
    data, _, document = pool(tmp_path, mode, 7)
    with (
        serve(engine, tmp_path, data_root=data) as origin,
        browser.new_context(viewport={"width": width, "height": 900}, reduced_motion="reduce") as context,
    ):
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(8500)
        page.goto(origin + "/formulas/" + source["id"])
        page.get_by_text("用此公式新建研究", exact=True).click()
        handoff = origin + "/research/new?formula=" + source["id"] + ".1"
        expect(page).to_have_url(handoff)
        page.get_by_text(label, exact=True).first.click()
        expect(page.get_by_text(source["name"] + " · 第 1 版", exact=True).first).to_be_visible()
        expect(page.locator(".saved-factor-select")).to_be_visible()
        submit = page.get_by_role("button", name="提交研究")
        expect(submit).to_be_enabled()
        screen(page, mode + "-saved-formula")
        task_id = queued(page, submit.click, "/research/tasks")
        task = execute(task_id)
        assert task["status"] == "succeeded", task.get("error")
        assert task["request"]["data"]["mode"] == mode
        assert task["request"]["data"]["warehouse_id"] == document["data"]["warehouse_id"]
        (factor,) = task["request"]["factors"]
        assert factor["saved_formula"]["formula_id"] == source["formula_id"] and factor["weight"] == 1
        assert store.get("backtests", task["result"]["backtest_run_id"])["trades"]
        page.goto(origin + "/backtests/" + task["result"]["backtest_run_id"])
        page.get_by_text("用此配置新建研究", exact=True).click()
        expect(page.get_by_text(source["name"] + " · 第 1 版", exact=True).first).to_be_visible()
        expect(page.get_by_role("radio", name=label, exact=True)).to_be_checked()
        ready(post(client, f"/{source['id']}/remove", {"revision": 1}, "retire-before-handoff"))
        page.goto(handoff)
        expect(page.get_by_text("所选公式已更新或删除", exact=False)).to_be_visible()
        expect(page.get_by_role("button", name="提交研究")).to_have_count(0)
        assert not errors


@pytest.mark.parametrize("width", [1440, 390])
def test_formula_research_profile(engine, mixed, tmp_path, browser, width):
    client, queue, store, execute, _, saved, request = mixed
    request["evaluation"]["horizons"] = [1, 3]
    first = execute(ready(submit(client, request, "profile-first"), 202)["id"])
    assert first["status"] == "succeeded", first.get("error")
    evaluation = first["result"]["evaluation_run_id"]
    report = store.get("evaluations", evaluation)
    key = first["request"]["factors"][1]["id"]
    diagnostics = report["factors"][key]["horizons"]
    assert diagnostics["1"]["summary"]["rank_ic"]["mean"] != diagnostics["3"]["summary"]["rank_ic"]["mean"]
    request["factors"] = [{**request["factors"][1], "weight": 1}]
    second = execute(ready(submit(client, request, "profile-second"), 202)["id"])
    assert second["status"] == "succeeded", second.get("error")
    identifier = saved["id"]
    ready(post(client, f"/{identifier}/edit", {**FORMULA, "name": "同式新版本", "revision": 1}, "profile-rename"))
    with (
        serve(engine, tmp_path, data_root=tmp_path / "data") as origin,
        browser.new_context(viewport={"width": width, "height": 960}, reduced_motion="reduce") as context,
    ):
        page = context.new_page()
        page.set_default_timeout(8500)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{origin}/formulas/{identifier}?revision=1")
        page.get_by_text("研究档案", exact=True).click()
        expect(page.get_by_text("单因子 Qlib 回测", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="查看回测", exact=True)).to_have_attribute(
            "href", "/backtests/" + second["result"]["backtest_run_id"]
        )
        expect(page.get_by_text("用此公式新建研究", exact=True)).to_have_count(0)
        page.get_by_role("combobox", name="研究样本").click()
        page.locator(".ant-select-dropdown:visible").get_by_text("组合内", exact=False).first.click()
        expect(page.get_by_text("组合 Qlib 回测", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="查看回测", exact=True)).to_have_attribute(
            "href", "/backtests/" + first["result"]["backtest_run_id"]
        )
        for horizon in ("1", "3"):
            page.get_by_text(horizon + " 日", exact=True).first.click()
            stats = page.locator(".formula-report-stats .ant-statistic-content")
            summary = diagnostics[horizon]["summary"]
            for index, actual in enumerate([summary["rank_ic"]["mean"], summary["rank_ic"]["ir"], summary["ic"]["ir"]]):
                expected = "—" if actual is None else f"{actual:.4f}".rstrip("0").rstrip(".")
                expect(stats.nth(index)).to_have_text(expected)
            group = diagnostics[horizon]["groups"][0]
            expect(page.get_by_text(f"Q1 {group['mean_return']:.2%} · {group['dates']} 日", exact=True)).to_be_visible()
        (peer,) = [p for p in report["correlations"]["pairs"] if p["first"] != p["second"]]
        expect(page.locator("#formula-results .formula-research-row strong").first).to_have_text(
            f"{peer['mean_rank_correlation']:.4f}".rstrip("0").rstrip(".")
        )
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
        screen(page, f"formula-research-{width}")
        page.get_by_role("link", name="完整评估").click()
        expect(page).to_have_url(f"{origin}/evaluations/{evaluation}?horizon=3")
        expect(page.get_by_role("radio", name="3 个交易日", exact=True)).to_be_checked()
        page.locator(f'a[href*="/formulas/{identifier}?revision=1&view=research"]').first.click()
        expect(page.get_by_role("radio", name="3 日", exact=True)).to_be_checked()
        expect(page.get_by_text("组合 Qlib 回测", exact=True)).to_be_visible()
        page.get_by_role("link", name="查看回测", exact=True).click()
        shortcut = page.get_by_role("link", name="公式研究档案", exact=True)
        expect(shortcut).to_be_visible()
        if width <= 390:
            shortcut.click()
        else:
            page.get_by_role("tab", name="参数与口径", exact=True).click()
            details = page.get_by_role("link", name="查看研究档案", exact=True)
            expect(details).to_have_attribute("href", shortcut.get_attribute("href"))
            details.click()
        expect(page.get_by_text("已定位来源账户。", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="查看回测", exact=True)).to_have_attribute(
            "href", "/backtests/" + first["result"]["backtest_run_id"]
        )
        page.get_by_role("combobox", name="档案版本").click()
        page.locator(".ant-select-dropdown:visible").get_by_text("第 2 版", exact=True).click()
        expect(page.get_by_text("该版本暂无已保存的因子评估", exact=False)).to_be_visible()
        expect(page.get_by_text("用此公式新建研究", exact=True)).to_be_visible()
        page.goto(f"{origin}/formulas/{identifier}?revision=2&view=research&evaluation={evaluation}&horizon=3")
        expect(page.get_by_text("指定评估或持有期不属于这个公式版本。")).to_be_visible()
        expect(page.locator(".formula-report-stats")).to_have_count(0)
        assert not errors and queue.list()["total"] == 2


def test_formula_profile_multi_account_chooser(engine, mixed, tmp_path, browser):
    client, _, _, execute, _, source, request = mixed
    extra = ready(post(client, "", {"name": "收盘变化", "expression": "close / lag(close, 2) - 1"}, "another"), 201)
    request["factors"][0] = {"weight": 0.55, "saved_formula": {"id": extra["id"], "revision": 1}}
    job = execute(ready(submit(client, request, "multi-profile-formulas"), 202)["id"])
    assert job["status"] == "succeeded", job.get("error")
    run = job["result"]["backtest_run_id"]
    with (
        serve(engine, tmp_path, data_root=tmp_path / "data") as origin,
        browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True) as context,
    ):
        page = context.new_page()
        page.set_default_timeout(8000)
        for item in [source, extra]:
            page.goto(f"{origin}/backtests/{run}")
            page.get_by_role("button", name="公式研究档案").tap()
            page.get_by_role("menuitem", name=item["name"] + " · 第 1 版", exact=True).tap()
            expect(page).to_have_url(f"{origin}/formulas/{item['id']}?revision=1&view=research&account={run}")
            expect(page.get_by_role("heading", name=item["name"], exact=True)).to_be_visible()
            expect(page.get_by_text("已定位来源账户。", exact=True)).to_be_visible()
            expect(page.get_by_role("link", name="查看回测", exact=True)).to_have_attribute("href", "/backtests/" + run)
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")


def test_group_size_and_independent_holding_comparison(engine, mixed, tmp_path, browser):
    client, _, store, execute, _, _, request = mixed
    codes = [f"{600010 + i}.SH" for i in range(100)]
    publish_four_stocks(tmp_path / "data", codes=codes, identifier="mixed-hundred", slope_step=0.00013)
    request["name"] = "百股分组 · 合成样本"
    request["data"].update(snapshot_id="mixed-hundred", codes=codes)
    request["evaluation"] = {"horizons": [1], "auto_max_groups": 10}
    auto = execute(ready(submit(client, request, "groups-hundred"), 202)["id"])
    assert auto["status"] == "succeeded", auto.get("error")
    first = store.get("evaluations", auto["result"]["evaluation_run_id"])
    assert first["metadata"]["evaluation"]["groups"] == 5
    assert first["methodology"]["grouping"]["basis"] == 100
    with (
        serve(engine, tmp_path, data_root=tmp_path / "data") as origin,
        browser.new_context(viewport={"width": 1440, "height": 960}, reduced_motion="reduce") as context,
    ):
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.set_default_timeout(10000)
        url = origin + "/research/new?from=" + auto["id"]
        page.goto(url)
        page.get_by_text("5. 因子评估", exact=True).click()
        maximum = page.get_by_label("自动分组上限", exact=True)
        expect(maximum).to_have_value("10")
        maximum.fill("25")
        maximum.blur()
        expect(maximum).to_have_value("25")
        expect(page.get_by_text("5 组 · 每组约 20 只", exact=True)).to_be_visible()
        maximum.fill("10")
        maximum.blur()
        page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        screen(page, "auto-groups", full_page=False)
        page.get_by_text("手动", exact=True).last.click()
        count = page.get_by_label("分组数", exact=True)
        count.fill("20")
        count.blur()
        expect(page.get_by_text("20 组 · 每组约 5 只", exact=True)).to_be_visible()
        task_id = queued(page, page.get_by_role("button", name="提交研究").click, "/research/tasks")
        task = execute(task_id)
        assert task["status"] == "succeeded", task.get("error")
        assert task["request"]["evaluation"] == {"horizons": [1], "groups": 20, "min_cross_section": 3}
        evaluation = task["result"]["evaluation_run_id"]
        report = store.get("evaluations", evaluation)
        groups = report["factors"]["composite"]["horizons"]["1"]["groups"]
        assert len(groups) == 20 and all(row["observations"] > 0 for row in groups)
        assert (
            first["factors"]["composite"]["horizons"]["1"]["summary"]["rank_ic"]
            == report["factors"]["composite"]["horizons"]["1"]["summary"]["rank_ic"]
        )
        page.goto(origin + "/evaluations/" + evaluation)
        chart = page.locator(".chart-with-note").first
        tags = chart.locator(".ant-tag")
        expect(tags).to_have_count(10)
        expect(tags.first).to_contain_text("Q11 ")
        expect(tags.last).to_contain_text("Q20 ")
        chart.evaluate("el=>el.scrollIntoView({block: 'center'})")
        screen(page, "manual-groups", full_page=False)
        chart.locator(".ant-pagination-item-1").click()
        expect(tags.first).to_contain_text("Q1 ")
        expect(tags.last).to_contain_text("Q10 ")
        expect(tags).to_have_count(10)
        page.set_viewport_size({"width": 390, "height": 900})
        # The previous page's tags survive a viewport change. Wait for both the
        # mobile shell and ECharts' ResizeObserver before measuring overflow.
        expect(page.get_by_test_id("nav-toggle")).to_be_visible()
        page.wait_for_function("""() => {
            const plots = [...document.querySelectorAll(".chart-with-note .chart")];
            return plots.length > 0 && plots.every(plot => {
                const canvas = plot.querySelector("canvas");
                return canvas && canvas.clientWidth > 0 && Math.abs(canvas.clientWidth - plot.clientWidth) <= 1;
            });
        }""")
        expect(tags.last).to_contain_text("Q10 ")
        assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth + 1")
        chart.evaluate("el=>el.scrollIntoView({block: 'center'})")
        screen(page, "manual-groups-390", full_page=False)
        page.set_viewport_size({"width": 1440, "height": 960})
        page.goto(url)
        button(page, "对照不同持股数").click()
        page.get_by_label("目标持股数序列").fill("1, 3, 3")
        submitted = []

        def collect(response):
            if response.request.method == "POST" and response.url.endswith("/research/tasks"):
                submitted.append(response.json()["id"])

        page.on("response", collect)
        button(page, "提交 2 个独立账户").click()
        expect(button(page, "刷新结果")).to_be_visible()
        assert len(set(submitted)) == 2
        results = [execute(identifier) for identifier in submitted]
        assert all(row["status"] == "succeeded" for row in results), [r.get("error") for r in results]
        assert [row["request"]["backtest"]["topk"] for row in results] == [1, 3]
        assert len({row["result"]["factor_run_id"] for row in results}) == 1
        ids = [row["result"]["backtest_run_id"] for row in results]
        assert ids[0] != ids[1]
        accounts = [store.get("backtests", value) for value in ids]
        assert accounts[0]["equity"] != accounts[1]["equity"]
        button(page, "刷新结果").click()
        for k, account, identifier in zip((1, 3), accounts, ids, strict=True):
            row = page.locator(f'.ant-modal tr[data-row-key="{k}"]')
            expect(row.locator("td").nth(2)).to_have_text(f"{account['equity'][-1]['equity'] - 1:.2%}")
            expect(row.get_by_role("link", name="查看回测")).to_have_attribute("href", "/backtests/" + identifier)
        screen(page, "holdings-comparison", full_page=False)
        assert not errors
