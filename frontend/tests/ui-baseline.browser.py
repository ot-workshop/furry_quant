"""Render the built app in Chromium and fail on measurable UI regressions."""

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from playwright.sync_api import expect, sync_playwright

ORIGIN = "http://127.0.0.1:4173"
SIZES = ((1440, 900), (1366, 768), (1024, 900), (390, 844), (320, 568))
TABS = {
    "updates": "统一更新",
    "backups": "备份与恢复",
    "datasets": "研究数据集",
    "market": "行情下载",
    "financial": "财务数据",
    "industry": "行业数据",
    "database": "数据库",
}
HISTORICAL = {
    "/": "工作台",
    "/research/new": "新建研究",
    "/tasks": "任务中心",
    "/backtests": "回测",
    "/backtests/missing": "回测",
    "/factors": "因子评分",
    "/evaluations": "因子评估",
    "/evaluations/missing": "因子评估",
    "/experiments": "方案比较",
    "/experiments/missing": "方案比较",
    "/experiments/new": "新建方案比较",
    "/experiments/new?mode=comparison": "收益来源对照",
    **{f"/data?tab={name}": "数据管理" for name in TABS},
}
ADDED = {
    "/compare": "回测差异对照",
    "/backtests?state=soft_deleted": "回测",
    "/backtests/removed-fixture": "已移出测试回测",
    "/formulas": "公式库",
    "/formulas/missing?revision=1": "公式库",
    "/factor-build/from-text": "文字转因子",
    "/factor-research": "因子筛选",
    "/factor-research/samples": "自动生成候选",
    "/forward-registrations": "前瞻登记",
    "/forward-registrations/new": "新建前瞻登记",
    "/forward-registrations/missing": "前瞻登记详情",
}
TASK_FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "ui-task-actions.json").read_text(encoding="utf-8"))
EMPTY = {"items": [], "total": 0}
STYLE = ("height", "fontSize", "fontWeight", "borderRadius", "color", "backgroundColor", "borderColor")
BOX = """e => {
  const {left, top, right, width, height} = e.getBoundingClientRect();
  const css = getComputedStyle(e);
  const props = ['fontSize','fontWeight','lineHeight','paddingInlineStart',
                 'borderRadius','color','backgroundColor','borderColor'];
  return {left, top, right, width, height, ...Object.fromEntries(props.map(p => [p, css[p]]))};
}"""


def input_fixtures():
    folder = Path(__file__).parent
    spec = importlib.util.spec_from_file_location("density", folder / "desktop-density.browser.py")
    density = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(density)
    uri = json.dumps((folder / "fixtures.mjs").resolve().as_uri())
    javascript = f"import {{options}} from {uri}; console.log(JSON.stringify(options()))"
    options = json.loads(subprocess.check_output(["node", "--input-type=module", "-e", javascript], encoding="utf-8"))
    source, experiment = TASK_FIXTURE["source"], TASK_FIXTURE["experiment"]
    tasks = [
        {**source, "id": "task-short", "name": "我的研究"},
        {**source, "id": "task-long", "name": "十年来动量因子与低波动组合的回测及评估" * 5},
        {**experiment, "id": "task-single", "name": "收益来源对照"},
        {
            **source,
            "id": "task-failed",
            "name": "无结果的研究",
            "status": "failed",
            "result": None,
            "error": "样例预热不足",
        },
        {
            **source,
            "id": "task-queued",
            "name": "等候运行的研究",
            "status": "queued",
            "result": None,
            "started_at": None,
            "finished_at": None,
        },
    ]
    return density.fixture, options, tasks


def fixture_handler(dist):
    density, options, tasks = input_fixtures()
    fixtures = {
        "/research/options": options,
        "/research/tasks": {"items": tasks, "total": len(tasks)},
        "/formulas/draft/status": {"available": False},
        "/formulas/search/options": {"available": False, "reason": "请选择已登记样例", "samples": []},
        "/alpha-lab/models": {"items": [], "tasks": []},
        "/health": {"status": "ok", "read_only": False},
        "/data-status": {"snapshots": [], "historical_indices": [], "market_universes": [], "database": None},
        "/research/data-updates": {"jobs": [], "schedule": None, "market_versions": []},
        "/research/market-download": {"jobs": [], "versions": [], "worker_running": False},
        "/research/financial-download": {"jobs": [], "version": None, "market_versions": [], "worker_running": False},
        "/research/industry-download": {"jobs": [], "versions": [], "version": None, "worker_running": False},
        "/research/backups": {
            "backups": [],
            "jobs": [],
            "backup_root": "/backups",
            "restore_root": "/restores",
            "coverage": [],
        },
        "/forward-registrations": {"items": [], "total": 0, "has_more": False},
        "/forward-registrations/sources": {"items": [], "has_more": False},
        "/formulas": {"items": []},
        "/factor-runs": {"items": [], "total": 0},
        "/experiments": {"items": [], "total": 0},
        "/backtests/removed-fixture/lifecycle": {
            "run_id": "removed-fixture",
            "name": "已移出测试回测",
            "state": "soft_deleted",
            "version": 2,
            "purge_available": True,
            "audit": [],
        },
    }
    fixtures.update({f"/research/tasks/{task['id']}": task for task in tasks})

    def handle(route):
        parsed = urlsplit(route.request.url)
        path = parsed.path
        if path.startswith("/assets/") or path == "/favicon.ico":
            asset = dist / path.lstrip("/")
            return route.fulfill(path=asset) if asset.is_file() else route.fulfill(status=404)
        if not path.startswith("/api/"):
            return route.fulfill(path=dist / "index.html", content_type="text/html")
        if route.request.method != "GET":
            return route.fulfill(status=405, json={"detail": "Fixture only serves reads"})
        name = path.removeprefix("/api/v1")
        if name in fixtures:
            return route.fulfill(json=fixtures[name])
        if "/missing" in path or "/backtests/removed-fixture" in path:
            return route.fulfill(status=404, json={"detail": "未找到测试记录"})
        if name == "/backtests":
            payload = EMPTY if "soft_deleted" in parsed.query else density(path)
            return route.fulfill(json={**payload, "lifecycle_available": True})
        payload = density(path)
        if payload is not None:
            return route.fulfill(json=payload)
        return route.fulfill(status=404, json={"detail": "No test record for this endpoint"})

    return handle


def same_style(left, right, *, touch=False):
    differences = {
        key: (left[key], right[key]) for key in STYLE if left[key] != right[key] and (not touch or key != "height")
    }
    assert not differences, differences


def backtest_filters(page, width, record):
    for key in ("活动", "已移出"):
        label = page.get_by_text(key, exact=True).locator("xpath=ancestor::label[1]")
        expect(label).to_be_visible()
        record[key] = label.evaluate(BOX)
    search = page.locator(".ant-input-affix-wrapper").first
    expect(search).to_be_visible()
    record["search"] = search.evaluate(BOX)
    assert abs(record["活动"]["top"] - record["已移出"]["top"]) <= 1, record
    if width >= 1024:
        assert abs(record["search"]["top"] - record["活动"]["top"]) <= 1, record


def task_actions(page, width, record):
    research = TASK_FIXTURE["source"]["result"]
    comparison = TASK_FIXTURE["experiment"]["result"]
    factor_query = urlencode({"run": research["factor_run_id"], "date": research["factor_as_of"]})
    research_links = {
        "回测": f"/backtests/{research['backtest_run_id']}",
        "因子评分": f"/factors?{factor_query}",
        "因子评估": f"/evaluations/{research['evaluation_run_id']}",
    }
    links_by_task = {
        "task-short": research_links,
        "task-long": research_links,
        "task-single": {"查看方案比较": f"/experiments/{comparison['experiment_run_id']}"},
        "task-failed": {},
        "task-queued": {},
    }
    for identifier, expected_links in links_by_task.items():
        row = page.locator(f'[data-task-id="{identifier}"]')
        details = row.get_by_role("button", name="详情", exact=True)
        expect(details).to_be_visible()
        boxes = {}
        record[identifier] = boxes
        results = row.locator(".task-row-actions")
        expect(
            results.get_by_role("link"), f"{identifier}: expected result links {list(expected_links)}"
        ).to_have_count(len(expected_links))
        for name, href in expected_links.items():
            link = results.get_by_role("link", name=name, exact=True)
            expect(link, f"{identifier}: {name} must be visible").to_be_visible()
            expect(link, f"{identifier}: {name} must open the fixture result").to_have_attribute("href", href)
            boxes[name] = link.evaluate(BOX)
        for name in ("复用配置", "用此配置新建对照", "详情", "取消"):
            action = row.get_by_role("button", name=name, exact=True)
            if action.count():
                boxes[name] = action.evaluate(BOX)
        expected_height = 32 if width >= 1024 else 44
        assert {(box["fontSize"], box["height"]) for box in boxes.values()} == {("14px", expected_height)}, boxes
        if width >= 1024:
            edge = row.locator(".task-row-main").evaluate(BOX)["right"]
            ends = {}
            for box in boxes.values():
                line = next((top for top in ends if abs(top - box["top"]) <= 2), box["top"])
                ends[line] = max(ends.get(line, 0), box["right"])
            assert all(edge - right <= 8 for right in ends.values()), {"edge": edge, "actions": boxes}
        details.press("Enter")
        close = row.get_by_role("button", name="收起详情", exact=True)
        expect(close).to_have_attribute("aria-expanded", "true")
        close.press("Space")
        expect(details).to_have_attribute("aria-expanded", "false")


def regressions(page, path, width, record):
    if path == "/":
        create = page.locator(".app-header").get_by_role("button", name="新建研究")
        create.press("Enter")
        expect(page).to_have_url(ORIGIN + "/research/new")
    elif path == "/backtests":
        backtest_filters(page, width, record)
        group = page.get_by_role("radiogroup", name="回测状态")
        active = group.get_by_role("radio", name="活动")
        expect(active).to_be_checked()
        if width <= 390:
            group.get_by_text("已移出", exact=True).tap()
        else:
            active.press("ArrowRight")
        expect(group.get_by_role("radio", name="已移出")).to_be_checked()
        expect(page).to_have_url(ORIGIN + "/backtests?state=soft_deleted")
        expect(page.get_by_text("没有已移出的回测", exact=True)).to_be_visible()
    elif path == "/compare":
        page.reload()
        expect(page.get_by_role("heading", name="回测差异对照")).to_be_visible()
    elif path == "/tasks":
        task_actions(page, width, record)
    elif path == "/forward-registrations":
        action = page.get_by_role("link", name="新建登记")
        expect(action).to_be_visible()
        record["registration"] = action.evaluate(BOX)
        same_style(record["newResearch"], record["registration"], touch=width <= 390)
        if width <= 390:
            assert record["registration"]["height"] >= 44, record["registration"]
        action.press("Enter")
        expect(page.get_by_role("heading", name="新建前瞻登记")).to_be_focused()
    elif path == "/formulas":
        for name in ("手写公式", "校验表达式", "试算", "保存公式"):
            control = page.get_by_role("button", name=name)
            expect(control).to_be_visible()
            record[name] = control.evaluate(BOX)
        expected_height = 32 if width >= 1024 else 44
        assert all(record[name]["height"] == expected_height for name in ("手写公式", "校验表达式", "试算", "保存公式"))
        expect(page.get_by_role("button", name="校验表达式")).to_be_disabled()
        expect(page.get_by_role("button", name="保存公式")).to_be_disabled()
    elif path == "/factor-build/from-text":
        manual = page.get_by_role("link", name="手写公式", exact=True)
        recheck = page.get_by_role("button", name="重新检查配置", exact=True)
        expect(manual).to_be_visible()
        expect(recheck).to_be_enabled()
        record.update(manual=manual.evaluate(BOX), recheck=recheck.evaluate(BOX))
        same_style(record["recheck"], record["manual"])
        manual.press("Enter")
        expect(page).to_have_url(ORIGIN + "/formulas")
    elif path == "/backtests/removed-fixture":
        action = page.get_by_role("button", name="彻底删除", exact=True)
        expect(action).to_be_visible()
        record["danger"] = action.evaluate(BOX)
        assert record["danger"]["backgroundColor"] == record["danger"]["borderColor"], record["danger"]
        assert record["danger"]["backgroundColor"] != "rgba(0, 0, 0, 0)", record["danger"]
        action.press("Enter")
        dialog = page.get_by_role("dialog")
        expect(dialog).to_be_visible()
        confirm = dialog.get_by_role("button", name="彻底删除", exact=True)
        expect(confirm).to_be_disabled()
        identifier = dialog.get_by_role("textbox", name="输入完整回测编号确认")
        identifier.fill("removed")
        expect(confirm).to_be_disabled()
        identifier.fill("removed-fixture")
        expect(confirm).to_be_enabled()
        page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(action).to_be_focused()


def measure(page, path, title, theme, width, record, baseline):
    page.goto(ORIGIN + path)
    heading = page.locator(".page-header").get_by_role("heading", name=title, exact=True)
    expect(heading).to_be_visible()
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    page.evaluate("document.fonts.ready")
    research = page.locator(".app-header").get_by_role("button", name="新建研究")
    expect(research).to_be_visible()
    record.update(
        heading=heading.evaluate(BOX),
        newResearch=research.evaluate(BOX),
        overflow=page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"),
    )
    if not baseline:
        # Historic market download controls already overflow at narrow widths.
        # Keep the better current limit until that form is fixed separately.
        inherited_overflow = {320: 78, 390: 8}.get(width, 0) if path == "/data?tab=market" else 0
        max_overflow = inherited_overflow + 1
        assert record["overflow"] <= max_overflow, record["overflow"]
        heading_style = {key: record["heading"][key] for key in ("fontSize", "fontWeight", "lineHeight")}
        assert heading_style == {"fontSize": "24px", "fontWeight": "600", "lineHeight": "32px"}, heading_style
        background = {"light": "rgb(47, 111, 237)", "dark": "rgb(43, 97, 204)"}[theme]
        assert all(
            record["newResearch"][key] == value
            for key, value in {
                "height": 32,
                "fontSize": "14px",
                "fontWeight": "400",
                "borderRadius": "8px",
                "color": "rgb(255, 255, 255)",
                "backgroundColor": background,
            }.items()
        ), record["newResearch"]
    if path.startswith("/data?tab="):
        tab = page.get_by_role("tab", name=TABS[path.split("=")[-1]], exact=True)
        expect(tab).to_have_attribute("aria-selected", "true")
    if not baseline:
        regressions(page, path, width, record)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--baseline", action="store_true", help="Measure the pinned historical build")
    parser.add_argument("--width", type=int, action="append", choices=[width for width, _ in SIZES])
    parser.add_argument("--theme", choices=("light", "dark"))
    parser.add_argument("--path", action="append", help="Run only named routes")
    args = parser.parse_args()
    dist, output = args.dist.resolve(), args.out.resolve()
    assert (dist / "index.html").is_file(), f"Build the frontend before checking {dist}"
    output.mkdir(parents=True, exist_ok=True)
    cases = []
    routes = HISTORICAL if args.baseline else {**HISTORICAL, **ADDED}
    fixture = fixture_handler(dist)
    expect.set_options(timeout=8000)
    with sync_playwright() as playwright, playwright.chromium.launch() as browser:
        for width, height in SIZES:
            if args.width and width not in args.width:
                continue
            for theme in ("light", "dark"):
                if args.theme and theme != args.theme:
                    continue
                with browser.new_context(
                    viewport={"width": width, "height": height},
                    locale="zh-CN",
                    color_scheme=theme,
                    reduced_motion="reduce",
                    is_mobile=width <= 390,
                    has_touch=width <= 390,
                ) as context:
                    context.route(f"{ORIGIN}/**", fixture)
                    for path, title in routes.items():
                        if args.path and path not in args.path:
                            continue
                        page = context.new_page()
                        page.set_default_timeout(8000)
                        errors = []
                        page.on("pageerror", lambda error, errors=errors: errors.append(str(error)))
                        metrics = {}
                        case = {"path": path, "theme": theme, "width": width, "measurements": metrics}
                        try:
                            measure(page, path, title, theme, width, metrics, args.baseline)
                            assert not errors, errors
                        except Exception as error:
                            case["error"] = str(error)
                            case["pageErrors"] = errors
                            screenshot = f"{width}-{theme}-{len(cases):03d}.png"
                            try:
                                page.screenshot(path=output / screenshot, animations="disabled", timeout=5000)
                            except Exception as screenshot_error:
                                case["screenshot_error"] = str(screenshot_error)
                            else:
                                case["screenshot"] = screenshot
                            print(f"FAIL {width} {theme} {path}: {error}", file=sys.stderr, flush=True)
                        finally:
                            cases.append(case)
                            page.close()
        report = {"browser": browser.version, "cases": cases}
    (output / "measurements.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    failed = sum("error" in item for item in cases)
    print(f"Browser checks: {len(cases)} cases, {failed} failed")
    return int(not cases or bool(failed))


if __name__ == "__main__":
    raise SystemExit(main())
