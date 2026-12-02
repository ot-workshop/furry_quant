"""Verify action sizing and backtest filters on the built frontend and isolated API."""

# ruff: noqa: E402
import re
import sys
from pathlib import Path

import pytest
from playwright.sync_api import expect

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tests" / "integration")]
from test_backtest_lifecycle_postgres import document, mutate, setup
from test_forward_registration_browser import activate, screen, serve
from test_forward_registration_browser import browser as browser
from test_forward_registration_browser import engine as engine
from test_forward_registration_browser import pytestmark as pytestmark


def measure(control):
    return control.evaluate("""element => {
        const css = getComputedStyle(element);
        const box = element.getBoundingClientRect();
        return {top: box.top, right: box.right, height: box.height,
            font: css.fontSize, weight: css.fontWeight, radius: css.borderRadius,
            border: css.border, padding: css.paddingInline, gap: css.gap,
            color: css.color, background: css.backgroundColor, shadow: css.boxShadow};
    }""")


def visit(page, label, mobile):
    if mobile:
        page.get_by_role("button", name="打开导航", exact=True).tap()
    page.get_by_role("menuitem", name=re.compile(f"{re.escape(label)}$")).click()


@pytest.mark.parametrize("width", (1440, 1366, 1024, 390, 320))
@pytest.mark.parametrize("theme", ("light", "dark"))
def test_preview_action_layout_and_navigation(engine, tmp_path, browser, width, theme):
    store, _, client = setup(tmp_path, engine)
    for run in ("active-fixture", "removed-fixture"):
        item = document(run, positions=False)
        item["summary"]["name"] = run
        store.publish("backtests", run, item)
    assert mutate(client, "hide", 0, "removed-fixture").status_code == 200
    mobile = width <= 390
    with (
        serve(engine, tmp_path, data_root=tmp_path / "data") as origin,
        browser.new_context(
            viewport={"width": width, "height": 900},
            color_scheme=theme,
            is_mobile=mobile,
            has_touch=mobile,
            reduced_motion="reduce",
        ) as context,
    ):
        page = context.new_page()
        page.set_default_timeout(8000)
        page.goto(origin)
        visit(page, "前瞻登记", mobile)
        heading = page.get_by_role("heading", name="前瞻登记", exact=True)
        expect(heading).to_be_visible()
        research = page.get_by_role("banner").get_by_role("button", name="新建研究")
        new = page.get_by_role("link", name="新建登记")
        expect(new).to_have_attribute("href", "/forward-registrations/new")
        reference, registration = measure(research), measure(new)
        assert registration["weight"] == reference["weight"], (reference, registration)
        for field in ("font", "radius", "border", "color", "background", "shadow"):
            assert registration[field] == reference[field], (field, reference, registration)
        if mobile:
            assert registration["height"] >= 44
        else:
            for field in ("height", "padding", "gap"):
                assert registration[field] == reference[field], (field, reference, registration)
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        assert new.locator(".anticon-plus-circle").count() == 1
        screen(page, f"forward-{width}-{theme}", full_page=False)
        if not mobile:
            new.focus()
            page.keyboard.press("Shift+Tab")
            page.keyboard.press("Tab")
            expect(new).to_be_focused()
            assert new.evaluate(
                "node => node.matches(':focus-visible') && getComputedStyle(node).outlineStyle !== 'none'"
            )
        activate(page, new, mobile)
        expect(page.get_by_role("heading", name="新建前瞻登记")).to_be_focused()
        page.go_back()
        expect(new).to_be_focused()
        if width == 1440:
            with context.expect_page() as opened:
                new.click(modifiers=["Control"])
            expect(opened.value).to_have_url(origin + "/forward-registrations/new")
            expect(page).to_have_url(origin + "/forward-registrations")
            opened.value.close()

        page.goto(origin + "/formulas")
        handwrite = page.get_by_role("button", name="手写公式", exact=True)
        validate = page.get_by_role("button", name="校验表达式")
        preview = page.get_by_role("button", name="试算", exact=True)
        save = page.get_by_role("button", name="保存公式")
        for control in (handwrite, validate, preview, save):
            expect(control).to_be_visible()
            height = measure(control)["height"]
            assert height >= 44 if mobile else height == reference["height"]
        expect(validate).to_be_disabled()
        expect(save).to_be_disabled()
        activate(page, handwrite, mobile)
        expression = page.get_by_role("textbox", name="表达式", exact=True)
        expect(expression).to_be_focused()
        expression.fill("adjusted_close")
        page.get_by_role("textbox", name="公式名称", exact=True).fill("收盘价")
        expect(validate).to_be_enabled()
        expect(save).to_be_enabled()
        expect(preview).to_be_disabled()
        expect(page.get_by_text("请先准备包含 2 至 50 只股票的受管固定快照。")).to_be_visible()
        assert measure(save)["background"] == reference["background"]
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        screen(page, f"formula-{width}-{theme}", full_page=False)

        page.goto(origin + "/factor-build/from-text")
        handwrite_link = page.get_by_role("link", name="手写公式", exact=True)
        recheck = page.get_by_role("button", name="重新检查配置", exact=True)
        status = "**/api/v1/formulas/draft/status"
        for error in (False, True):
            if error:
                page.route(status, lambda route: route.fulfill(status=503), times=1)
                recheck.press("Enter")
                expect(page.get_by_text("暂时无法确认推理配置", exact=False)).to_be_visible()
            expect(handwrite_link).to_have_attribute("href", "/formulas")
            expect(recheck).to_be_enabled()
            fallback, verify = measure(handwrite_link), measure(recheck)
            for field in ("height", "font", "weight", "radius", "padding", "color", "background", "shadow"):
                assert fallback[field] == verify[field], (field, fallback, verify)
            assert fallback["height"] >= 44 if mobile else fallback["height"] == reference["height"]
            assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
            screen(page, f"formula-{('error' if error else 'unconfigured')}-{width}-{theme}", full_page=False)
        activate(page, handwrite_link, mobile)
        expect(page.get_by_role("heading", name="公式库", exact=True)).to_be_focused()

        visit(page, "回测", mobile)
        group = page.get_by_role("radiogroup", name="回测状态")
        active = group.get_by_role("radio", name="活动")
        removed = group.get_by_role("radio", name="已移出")
        expect(active).to_be_checked()
        search = page.get_by_placeholder("按名称、编号或日期筛选")
        first, second = [measure(label) for label in group.locator("label").all()]
        search_box = measure(search.locator(".."))
        assert abs(first["top"] - second["top"]) <= 1, (first, second)
        if not mobile:
            assert abs(first["top"] - search_box["top"]) <= 1, (first, search_box)
            assert first["height"] == search_box["height"] == reference["height"]
        assert max(second["right"], search_box["right"]) <= width + 1
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        print(width, theme, reference, registration, first, second, search_box)
        expect(page.get_by_text("active-fixture", exact=True).first).to_be_visible()
        screen(page, f"backtest-{width}-{theme}", full_page=False)
        search.fill("no match")
        expect(page.get_by_text("active-fixture", exact=True)).to_have_count(0)
        search.locator("..").locator(".ant-input-clear-icon").click()
        expect(search).to_have_value("")
        expect(page.get_by_text("active-fixture", exact=True).first).to_be_visible()
        if mobile:
            group.get_by_text("已移出", exact=True).tap()
        else:
            active.focus()
            active.press("ArrowRight")
        expect(removed).to_be_checked()
        expect(page).to_have_url(re.compile(r"/backtests\?state=soft_deleted$"))
        expect(page.get_by_text("removed-fixture", exact=True).first).to_be_visible()
        expect(page.get_by_text("active-fixture", exact=True)).to_have_count(0)
        page.get_by_text("removed-fixture", exact=True).first.click()
        restore = page.get_by_role("button", name="恢复", exact=True)
        activate(page, restore, mobile)
        dialog = page.get_by_role("dialog")
        expect(dialog.get_by_role("button", name="取消", exact=True)).to_be_focused()
        confirm = dialog.get_by_role("button", name="恢复", exact=True)
        with page.expect_response(origin + "/api/v1/backtests/removed-fixture/restore") as restored:
            if mobile:
                confirm.tap()
            else:
                activate(page, confirm, mobile)
        assert restored.value.ok
        assert restored.value.json()["state"] == "active"
        page.goto(origin + "/backtests?state=soft_deleted")
        expect(page.get_by_text("没有已移出的回测", exact=True)).to_be_visible()
        page.goto(origin + "/backtests")
        expect(page.get_by_text("removed-fixture", exact=True).first).to_be_visible()
