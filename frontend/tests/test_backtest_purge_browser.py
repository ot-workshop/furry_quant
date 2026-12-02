"""Verify purge interaction with a built frontend and an isolated PostgreSQL API.

The browser drives real admissions and progress reads. This fixture has no
holdings file. It controls the worker outcome to cover all four user states
on Windows too; Linux file semantics are covered by PostgreSQL integration.
"""

# ruff: noqa: E402
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "tests" / "integration")]
from playwright.sync_api import expect
from sqlalchemy import func
from test_backtest_lifecycle_postgres import document, mutate, setup  # noqa: E402
from test_forward_registration_browser import browser as browser
from test_forward_registration_browser import engine as engine
from test_forward_registration_browser import screen, serve

from finance_quant.persistence import backtest_purge
from finance_quant.persistence.schema import backtest_purge as plan_table
from finance_quant.persistence.schema import research_run

pytestmark = pytest.mark.skipif(os.environ.get("FINANCE_QUANT_TEST_POSTGRES") != "1", reason="isolated PostgreSQL only")
RUN = "backtest-" + "synthetic123" * 7
DETAIL = f"/backtests/{RUN}"
API = "/api/v1" + DETAIL


@pytest.fixture
def removed(engine, tmp_path, monkeypatch):
    monkeypatch.setattr(backtest_purge, "supported", lambda: True)
    monkeypatch.setattr("finance_quant.web.backtests.supported", lambda: True)
    store, queue, client = setup(tmp_path, engine)
    store.publish("backtests", RUN, document(RUN, positions=False))
    assert mutate(client, "hide", 0, RUN).status_code == 200
    return store, queue


def activate(control, mobile):
    if mobile:
        control.tap()
    else:
        control.focus()
        control.press("Enter")


def assert_dialog_fits(page, dialog, mobile):
    dialog.evaluate("""node => Promise.all(
        [...node.getAnimations({subtree: true}), ...(node.parentElement?.getAnimations() ?? [])]
            .map(animation => animation.finished.catch(() => undefined))
    )""")
    if mobile:
        # The dialog entrance transform can temporarily scale the footer below 44 CSS pixels.
        page.wait_for_function("""() => {
            const buttons = document.querySelectorAll('[role="dialog"] .ant-modal-footer button');
            return buttons.length === 2 &&
                [...buttons].every(button => button.getBoundingClientRect().height >= 44);
        }""")
    assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
    bounds = dialog.bounding_box()
    viewport = page.viewport_size
    assert bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= viewport["width"]
    for name in ("取消", "彻底删除"):
        button = dialog.get_by_role("button", name=name, exact=True)
        box = button.bounding_box()
        assert box["y"] >= 0 and box["y"] + box["height"] <= viewport["height"]
        if mobile:
            assert box["height"] >= 44


def contrast_at_least_45(control):
    contrast = control.evaluate(r"""button => {
        const rgb = color => color.match(/[\d.]+/g).map(Number);
        const luminance = color => color.slice(0, 3).map(value => value / 255)
            .map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4)
            .reduce((sum, c, index) => sum + c * [0.2126, 0.7152, 0.0722][index], 0);
        const layer = (color, bottom) => {
            const rgba = rgb(color);
            const alpha = rgba[3] ?? 1;
            return bottom.map((value, i) => rgba[i] * alpha + value * (1 - alpha));
        };
        const backgrounds = [];
        for (let element = button; element; element = element.parentElement)
            backgrounds.push(getComputedStyle(element).backgroundColor);
        const background = backgrounds.reverse().reduce((base, color) => layer(color, base), [255, 255, 255]);
        const foreground = layer(getComputedStyle(button).color, background);
        const values = [luminance(foreground), luminance(background)].sort((a, b) => a - b);
        return (values[1] + 0.05) / (values[0] + 0.05);
    }""")
    assert contrast >= 4.5, contrast
    return contrast


def assert_purge_opener(page, opener, width, scheme):
    color = opener.evaluate("node => getComputedStyle(node).backgroundColor")
    channels = [float(value) for value in re.findall(r"[\d.]+", color)]
    assert len(channels) == 3 and channels[0] > 2 * max(channels[1:]), color
    print(f"{width}px {scheme} opener {color} contrast {contrast_at_least_45(opener):.2f}:1")
    opener.scroll_into_view_if_needed()
    screen(page, f"purge-opener-{width}-{scheme}", full_page=False)
    if width > 390:
        shadow = opener.evaluate("node => getComputedStyle(node).boxShadow")
        opener.hover()
        expect(opener).not_to_have_css("box-shadow", shadow)
        expect(opener).to_have_css("background-color", color)
        contrast_at_least_45(opener)
        screen(page, f"purge-hover-{width}-{scheme}", full_page=False)
        page.mouse.move(0, 0)
        opener.focus()
        page.keyboard.press("Shift+Tab")
        page.keyboard.press("Tab")
        expect(opener).to_be_focused()
        assert opener.evaluate(
            "node => node.matches(':focus-visible') && getComputedStyle(node).outlineStyle !== 'none'"
        )
        contrast_at_least_45(opener)
        screen(page, f"purge-focus-{width}-{scheme}", full_page=False)


@pytest.mark.parametrize(
    ("width", "scheme"),
    [
        (1440, "light"),
        (1440, "dark"),
        (1366, "dark"),
        (1024, "light"),
        (390, "light"),
        (390, "dark"),
        (320, "light"),
        (320, "dark"),
    ],
)
def test_confirm_purge_follow_progress_retry_and_inspect_tombstone(engine, removed, tmp_path, browser, width, scheme):
    store, queue = removed
    mobile = width <= 390
    with (
        serve(engine, tmp_path, data_root=tmp_path / "data") as origin,
        browser.new_context(
            viewport={"width": width, "height": 800 if mobile else 900},
            is_mobile=mobile,
            has_touch=mobile,
            color_scheme=scheme,
        ) as context,
    ):
        page = context.new_page()
        page.goto(origin + DETAIL)
        expect(page.get_by_text("已移出", exact=True)).to_be_visible()
        opener = page.locator("#root").get_by_role("button", name="彻底删除", exact=True)
        assert_purge_opener(page, opener, width, scheme)
        activate(opener, mobile)
        dialog = page.get_by_role("dialog", name="彻底删除")
        cancel = dialog.get_by_role("button", name="取消", exact=True)
        submit = dialog.get_by_role("button", name="彻底删除", exact=True)
        identifier = dialog.get_by_role("textbox", name="输入完整回测编号确认")
        expect(cancel).to_be_focused()
        expect(dialog.get_by_text("此操作不可恢复。", exact=False)).to_be_visible()
        expect(submit).to_be_disabled()
        identifier.fill(RUN.upper())
        expect(submit).to_be_disabled()
        assert_dialog_fits(page, dialog, mobile)
        screen(page, f"purge-confirm-{width}-{scheme}")
        if mobile:
            cancel.tap()
        else:
            page.keyboard.press("Escape")
        expect(dialog).not_to_be_visible()
        if not mobile:
            expect(opener).to_be_focused()
        assert queue.list()["total"] == 0

        activate(opener, mobile)
        identifier.fill(RUN)
        expect(submit).to_be_enabled()
        assert_dialog_fits(page, dialog, mobile)
        print(f"{width}px {scheme} confirm contrast {contrast_at_least_45(submit):.2f}:1")
        screen(page, f"purge-enabled-{width}-{scheme}")
        with page.expect_response(lambda value: value.url.endswith(API + "/purge")) as posted:
            activate(submit, mobile)
        receipt = posted.value.json()
        assert posted.value.status == 202, receipt
        task = receipt["purge"]["task_id"]
        expect(page.get_by_text("删除中", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="恢复", exact=True)).to_have_count(0)
        expect(page.get_by_role("link", name="查看删除任务")).to_have_attribute("href", f"/tasks?focus={task}")
        expect(page.get_by_role("heading", name=document(RUN, positions=False)["summary"]["name"])).to_be_focused()
        screen(page, f"purge-working-{width}-{scheme}")
        assert queue.claim() == task
        queue.finish(task, "failed", error="回测工件摘要与登记不一致。")
        expect(page.get_by_text("删除失败可重试", exact=True)).to_be_visible()
        expect(page.get_by_role("alert").get_by_text("回测工件摘要与登记不一致。")).to_be_visible()
        retry = page.locator("#root").get_by_role("button", name="重试彻底删除")
        screen(page, f"purge-failed-{width}-{scheme}")
        activate(retry, mobile)
        expect(cancel).to_be_focused()
        expect(submit).to_be_disabled()
        identifier.fill(RUN)
        with page.expect_response(lambda value: value.url.endswith(API + "/purge")) as replayed:
            activate(submit, mobile)
        retry_receipt = replayed.value.json()
        assert replayed.value.status == 202, retry_receipt
        purge = retry_receipt["purge"]
        assert purge["attempt"] == 2 and purge["purge_id"] == receipt["purge"]["purge_id"]
        assert queue.claim() == purge["task_id"]
        # Seal the fixture's empty file list and run the real SQL finalizer.
        with engine.begin() as connection:
            connection.execute(plan_table.update().where(plan_table.c.run_id == RUN).values(sealed_at=func.now()))
            backtest_purge._complete(connection, queue.get(purge["task_id"], private=True), queue, store)
        expect(page.get_by_text("已彻底删除", exact=True)).to_be_visible()
        page.reload()
        expect(page.get_by_text("已彻底删除", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="恢复", exact=True)).to_have_count(0)
        expect(page.get_by_role("button", name="彻底删除", exact=True)).to_have_count(0)
        expect(page.get_by_role("link", name="查看删除任务")).to_be_visible()
        page.get_by_text("操作记录", exact=True).click()
        expect(page.get_by_text("未认证操作者", exact=False).first).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth === innerWidth")
        screen(page, f"purge-tombstone-{width}-{scheme}")


def test_referenced_purge_keeps_navigable_inline_reason(engine, removed, tmp_path, browser):
    with engine.begin() as connection:
        connection.execute(
            research_run.insert().values(
                id="linked-experiment",
                category="experiments",
                name="已存档的对照",
                status="succeeded",
                summary={},
                configuration={},
                metadata={"name": "已存档的对照", "validation_kind": "return_comparison"},
                payload={"rows": [{"backtest_run_id": RUN}]},
                document_sha256="a" * 64,
            )
        )
    _, queue = removed
    with serve(engine, tmp_path, data_root=tmp_path / "data") as origin, browser.new_page() as page:
        page.goto(origin + DETAIL)
        page.get_by_role("button", name="彻底删除", exact=True).click()
        dialog = page.get_by_role("dialog", name="彻底删除")
        dialog.get_by_role("textbox", name="输入完整回测编号确认").fill(RUN)
        submit = dialog.get_by_role("button", name="彻底删除", exact=True)
        submit.click()
        link = dialog.get_by_role("link", name="已存档的对照")
        expect(link).to_be_visible()
        expect(link).to_have_attribute("href", "/experiments/linked-experiment")
        expect(submit).to_be_disabled()
        screen(page, "purge-reference-inline")
        link.click()
        expect(page).to_have_url(origin + "/experiments/linked-experiment")
        assert queue.list()["total"] == 0


def isolate_purge_polling(page):
    # Keep the interval cancellable while isolating the manual refresh request.
    page.add_init_script("""
        (() => {
            const setInterval = window.setInterval.bind(window);
            window.setInterval = (callback, delay, ...args) =>
                setInterval(callback, delay === 2000 ? 2147483647 : delay, ...args);
        })()
    """)


@pytest.mark.parametrize("width", [1440, 1366, 1024, 390, 320])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_keyboard_refresh_moves_focus_to_failed_retry(engine, removed, tmp_path, browser, width, scheme):
    _, queue = removed
    _, _, client = setup(tmp_path, engine)
    task = mutate(client, "purge", 1, RUN).json()["purge"]["task_id"]
    assert queue.claim() == task
    with (
        serve(engine, tmp_path) as origin,
        browser.new_context(viewport={"width": width, "height": 800}, color_scheme=scheme) as context,
    ):
        page = context.new_page()
        isolate_purge_polling(page)
        page.goto(origin + DETAIL)
        refresh = page.get_by_role("button", name="刷新状态")
        expect(refresh).to_be_visible()
        refresh.focus()
        queue.finish(task, "failed", error="回测工件摘要与登记不一致。")
        with page.expect_response(lambda value: value.url.endswith(API + "/lifecycle")):
            refresh.press("Enter")
        expect(page.get_by_text("删除失败可重试", exact=True)).to_be_visible()
        expect(page.get_by_role("button", name="重试彻底删除")).to_be_focused()
        warning = page.get_by_role("alert").filter(has_text="回测工件摘要与登记不一致。")
        expect(warning).to_have_class(re.compile(r"\bant-alert-warning\b"))
        screen(page, f"purge-refresh-focus-{width}-{scheme}")


@pytest.mark.parametrize("move_after_refresh", [False, True])
def test_update_preserves_focus_on_surviving_control(engine, removed, tmp_path, browser, move_after_refresh):
    _, queue = removed
    _, _, client = setup(tmp_path, engine)
    task = mutate(client, "purge", 1, RUN).json()["purge"]["task_id"]
    assert queue.claim() == task
    with serve(engine, tmp_path) as origin, browser.new_page() as page:
        if move_after_refresh:
            isolate_purge_polling(page)
        else:
            page.clock.install()
        page.goto(origin + DETAIL)
        task_link = page.get_by_role("link", name="查看删除任务")
        expect(task_link).to_be_visible()
        if not move_after_refresh:
            page.clock.pause_at(page.evaluate("Date.now()") + 500)
        task_link.focus()
        queue.finish(task, "failed", error="回测工件摘要与登记不一致。")
        if move_after_refresh:

            def focus_elsewhere(route):
                task_link.focus()
                route.continue_()

            page.route("**/lifecycle", focus_elsewhere, times=1)
            refresh = page.get_by_role("button", name="刷新状态")
            refresh.focus()
            with page.expect_response(lambda value: value.url.endswith(API + "/lifecycle")) as refreshed:
                refresh.press("Enter")
        else:
            with page.expect_response(lambda value: value.url.endswith(API + "/lifecycle")) as refreshed:
                page.clock.run_for(2000)
        assert refreshed.value.ok
        expect(page.get_by_text("删除失败可重试", exact=True)).to_be_visible()
        expect(task_link).to_be_focused()
