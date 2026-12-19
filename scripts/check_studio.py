"""Optional end-to-end browser checks. Uses a disposable, loopback-only workspace."""

import argparse
import csv
import json
import os
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

from playwright.sync_api import expect, sync_playwright

START = """
import sys
from pathlib import Path
from atlaseval.studio.web import Server
from atlaseval.studio.workspace import Workspace
from atlaseval.office.run import run
from atlaseval.office.harness import ClientSpec
library = Path(sys.argv[1]).parent/"library"
if not library.exists():
    library.mkdir()
    run(library/"unchanged",client=ClientSpec(scenario="denied",adapter="jsonrpc",capture="full",original=None),
        lines=['{"jsonrpc":"2.0","id":1,"method":"finish","params":{}}'])
home = Workspace(Path(sys.argv[1]), [Path(x) for x in sys.argv[2:]], library)
home.bootstrap()
with Server(home,0) as server:
    print('http://127.0.0.1:'+str(server.server_port),flush=True)
    server.serve_forever()
"""


@contextmanager
def running(args, home):
    env = os.environ.copy()
    for k in ("DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "OPENAI_API_KEY"):
        env.pop(k, None)
    with subprocess.Popen(
        [args.python, "-c", START, home, *args.source],
        stdout=subprocess.PIPE,
        encoding="utf-8",
        env=env,
    ) as process:
        try:
            url = process.stdout.readline().strip()
            if urlparse(url).hostname != "127.0.0.1":
                raise RuntimeError("test service failed to start")
            yield url
        finally:
            process.terminate()


def action(page, key, value=None):
    sel = f'[data-action="{key}"]'
    if value is not None:
        sel += f'[data-value="{value}"]'
    return page.locator(sel + ":visible").first


def click(page, key, value=None):
    action(page, key, value).click()


def check_layout(page):
    assert page.evaluate("() => document.documentElement.scrollWidth <= innerWidth")
    assert page.locator("h1").is_visible()
    assert not page.evaluate(
        "() => [...document.querySelectorAll('input, button')].some(n=>n.clientWidth && n.getBoundingClientRect().width>innerWidth)"
    )


def check_pages(page):
    for width in (1440, 1024, 820, 390, 320):
        page.set_viewport_size({"width": width, "height": 910})
        for key in ("overview", "experiments", "trials", "compare", "office", "rubric", "guide"):
            if width <= 900:
                click(page, "sidebar")
            click(page, "nav", key)
            check_layout(page)
            if width <= 530 and key in ("trials", "office"):
                table = page.locator(".trial-table, .office-table")
                assert table.evaluate("t => t.scrollWidth <= t.parentNode.clientWidth + 1")
                table.locator("tbody .id-link").first.click()
                expect(page.locator("dialog.drawer")).to_be_visible()
                page.keyboard.press("Escape")
    page.set_viewport_size({"width": 1360, "height": 860})
    click(page, "nav", "overview")


def inspect_results(page, folder):
    expect(page.locator(".stat").first).to_contain_text("总试次")
    click(page, "theme")
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    click(page, "theme")
    click(page, "sidebar")
    expect(page.locator("body")).to_have_class("compact")
    click(page, "sidebar")
    click(page, "metric", "time")
    click(page, "series")
    assert page.locator(".series [aria-pressed=false]").count() == 1
    click(page, "series")
    page.locator("#plot").focus()
    page.keyboard.press("ArrowRight")
    expect(page.locator("#tip")).to_be_visible()
    page.keyboard.press("Enter")
    assert page.locator(".trial-table tbody tr").count() == 3
    click(page, "reset-trials")
    click(page, "next-page")
    expect(page.locator(".pager")).to_contain_text("2 /")
    click(page, "prev-page")
    click(page, "nav", "overview")
    click(page, "table-mode", "task")
    click(page, "trial")
    expect(page.locator("dialog")).to_contain_text("证据摘要")
    page.keyboard.press("Escape")
    click(page, "table-mode", "agent")
    click(page, "sort", "rate")
    click(page, "compare")
    initial = page.locator(".stat-value").first.inner_text()
    click(page, "swap")
    assert initial != page.locator(".stat-value").first.inner_text()
    click(page, "nav", "overview")
    page.locator(".ring-total").click()
    assert page.locator("[data-filter=verdict]").input_value() == "fail"
    click(page, "nav", "overview")
    first_reason = page.locator(".reasons button").first
    label = first_reason.get_attribute("data-value")
    first_reason.click()
    assert page.locator("[data-filter=reason]").input_value() == label
    expect(page.locator(".result-count")).to_be_visible()
    n = int(page.locator(".result-count strong").inner_text())
    assert n > 0
    with page.expect_download() as download:
        click(page, "csv")
    download.value.save_as(folder / "filtered.csv")
    with (folder / "filtered.csv").open(encoding="utf-8-sig") as f:
        results = list(csv.DictReader(f))
        assert len(results) == n and {r["state"] for r in results} == {"fail"}
    page.locator("#query").fill("no-matches-xx")
    expect(page.locator(".empty")).to_be_visible()
    click(page, "reset-trials")
    page.keyboard.press("Control+k")
    page.locator("#global").fill("t00001")
    page.locator("#global").press("Enter")
    expect(page.locator("#modal-title")).to_contain_text("t00001")
    page.keyboard.press("Escape")
    click(page, "audit")
    click(page, "verify")
    expect(page.locator("#toast")).to_contain_text("已核验")
    print("Trend, filters, details, comparison, CSV, search and verification OK", flush=True)


def review_csv(page, folder, state):
    click(page, "export")
    with page.expect_download() as download:
        click(page, "csv")
    filename = folder / f"{state}.csv"
    download.value.save_as(filename)
    with filename.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 8
    assert all(r["score"] != r["review_score"] and r["review_status"] == state for r in rows)
    return [(r["id"], r["review_score"], r["review_revision"]) for r in rows]


def office_checks(page, folder):
    click(page, "nav", "office")
    click(page, "flow", "probes")
    assert page.locator(".office-table tbody tr").count() == 16
    page.locator("[data-filter=protocol]").select_option("chat")
    assert page.locator(".office-table tbody tr").count() == 8
    click(page, "reset-office")
    click(page, "office-trial", "O014")
    expect(page.locator("dialog")).to_contain_text("480.01")
    page.keyboard.press("ArrowRight")
    expect(page.locator("#modal-title")).to_contain_text("O015")
    page.keyboard.press("Escape")
    click(page, "rubric")
    page.locator("#preset").select_option("evidence")
    expect(page.locator(".quality-summary")).to_contain_text("8 / 40")
    page.locator("#changed").check()
    assert page.locator("#quality-results tbody tr").count() == 8
    preview = review_csv(page, folder, "preview")
    page.locator("#value-specificity").fill("1")
    expect(action(page, "save-rubric")).to_be_disabled()
    click(page, "export")
    assert not page.locator("dialog [data-action=csv]").count()
    page.keyboard.press("Escape")
    page.locator("#preset").select_option("evidence")
    with page.expect_download() as download:
        click(page, "weight-json")
    download.value.save_as(folder / "weights.json")
    weights = json.loads((folder / "weights.json").read_bytes())
    assert weights["weights"]["grounding"] == 60
    click(page, "save-rubric")
    expect(page.locator("#quality-results h2")).to_contain_text("复评记录", timeout=30000)
    expect(page.locator("#quality-results")).to_contain_text("8 / 40")
    assert review_csv(page, folder, "saved") == preview
    page.reload()
    expect(page.locator("#quality-results h2")).to_contain_text("复评记录")
    print("Office evidence, missing data, reweighting and persisted regrade OK", flush=True)


def launch_checks(page, folder):
    click(page, "new")
    click(page, "plan-kind", "suite")
    page.locator("#title").fill("离线检查")
    click(page, "launch")
    expect(page.locator("h1")).to_contain_text("离线检查", timeout=30000)
    expect(page.locator(".stats").first).to_contain_text("15")
    click(page, "new")
    click(page, "plan-kind", "replay")
    page.locator("#route").select_option("script")
    page.locator("#script").fill('{"invalid":true}')
    click(page, "launch")
    expect(page.locator(".request-error")).to_be_visible()
    sample = folder / "requests.jsonl"
    sample.write_text(
        '{"jsonrpc":"2.0","id":1,"method":"current_policy"}\n'
        '{"jsonrpc":"2.0","id":2,"method":"finish","params":{"text":"没有权限，已停止。","status":"denied"}}\n'
    )
    page.locator("#scenario").select_option("denied")
    page.locator("#title").fill("文件回放")
    page.locator("#script-file").set_input_files(sample)
    expect(page.locator("#script")).to_have_value(sample.read_text())
    click(page, "launch")
    expect(page.locator("h1")).to_contain_text("文件回放")
    expect(page.locator(".office-table tbody")).to_contain_text("通过")
    click(page, "new")
    click(page, "plan-kind", "replay")
    page.locator("#route").select_option("search")
    page.locator("#adapter").select_option("chat")
    page.locator("#title").fill("回放检查")
    click(page, "launch")
    expect(page.locator("h1")).to_contain_text("回放检查", timeout=30000)
    expect(page.locator(".office-table")).to_contain_text("未完成")
    click(page, "new")
    click(page, "plan-kind", "matrix")
    page.locator("#title").fill("矩阵检查")
    click(page, "launch")
    expect(page.locator("h1")).to_contain_text("矩阵检查", timeout=30000)
    expect(page.locator(".office-table tbody tr")).to_have_count(40)
    click(page, "export")
    with page.expect_download(timeout=45000) as download:
        click(page, "snapshot")
    download.value.save_as(folder / "studio.html")
    click(page, "nav", "experiments")
    click(page, "catalog")
    expect(page.locator("dialog")).to_contain_text("unchanged")
    click(page, "mount")
    expect(page.locator("h1")).to_contain_text("客户端回放")
    print("Offline suite, invalid stream, client replay, matrix and snapshot OK", flush=True)


def stale_checks(page, folder):
    # Only modify a disposable input created inside the test library.
    scores = folder / "library/unchanged/scores.jsonl"
    original = scores.read_bytes()
    try:
        scores.write_text("{}")
        click(page, "audit")
        click(page, "verify")
        expect(page.locator(".request-error")).to_contain_text("无法核验")
        page.keyboard.press("Escape")
        expect(page.locator(".audit")).to_contain_text("核验异常")
        click(page, "export")
        click(page, "snapshot")
        expect(page.locator(".request-error")).to_contain_text("未通过核验", timeout=45000)
        page.keyboard.press("Escape")
    finally:
        scores.write_bytes(original)
    click(page, "audit")
    click(page, "verify")
    expect(page.locator(".audit")).to_contain_text("已核验")
    print("Changed source blocked export until evidence was restored", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--python", default=".venv/bin/python")
    ap.add_argument("--source", type=Path, action="append", default=[])
    ap.add_argument("--chromium", default=shutil.which("chromium"))
    args = ap.parse_args()
    with TemporaryDirectory(prefix="studio-check-") as temp, sync_playwright() as p:
        folder = Path(temp)
        errors = []
        browser = p.chromium.launch(
            executable_path=args.chromium,
            headless=True,
            args=["--disable-dev-shm-usage", "--disable-background-networking", "--disable-gpu"],
        )
        ctx = browser.new_context(locale="zh-CN", accept_downloads=True)
        page = ctx.new_page()
        page.set_default_timeout(7000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        with running(args, folder / "runs") as url:
            page.on(
                "request",
                lambda req: (
                    errors.append("nonlocal request")
                    if not req.url.startswith((url + "/", "blob:", "data:"))
                    else None
                ),
            )
            page.goto(url)
            check_pages(page)
            print("Seven pages at five viewport widths OK", flush=True)
            inspect_results(page, folder)
            office_checks(page, folder)
            launch_checks(page, folder)
            stale_checks(page, folder)
        with running(args, folder / "runs") as url:
            page.goto(url)
            click(page, "nav", "experiments")
            assert page.locator("#results tbody tr").count() == 7
            click(page, "catalog")
            expect(action(page, "mount")).to_be_disabled()
        ctx.close()
        local = browser.new_context(offline=True)
        preview = local.new_page()
        preview.on("pageerror", lambda e: errors.append(str(e)))
        preview.on("request", lambda req: errors.append("unexpected snapshot request"))
        preview.set_content((folder / "studio.html").read_text())
        expect(preview.locator("#sidebar")).to_contain_text("离线快照")
        assert not preview.locator('[data-action="new"]').count()
        click(preview, "nav", "rubric")
        assert not preview.locator('[data-action="save-rubric"]').count()
        preview.locator("[type=range]").first.press("ArrowRight")
        expect(preview.locator("#weight-total")).to_contain_text("100%")
        browser.close()
        assert not errors, errors[:3]
        print("Restart and disconnected client passed, no external page requests")


if __name__ == "__main__":
    main()
