"""Black-box Windows release checks. Requires pywinauto and Pillow in the driver environment."""

import argparse
from collections import Counter
from contextlib import closing
import ctypes
import csv
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from urllib.parse import urlsplit
from zipfile import ZipFile

from pywinauto import Desktop, keyboard, mouse
import win32con
import win32gui
import win32process

from http_fixture import Reply, article_site, html, site


ROOT = Path(__file__).resolve().parents[1]


def wait(probe, description, timeout=25):
    end = monotonic() + timeout
    while monotonic() < end:
        if result := probe():
            return result
        sleep(.15)
    raise AssertionError(f"等待超时：{description}")


def native(pid, prefix):
    return next((w for w in Desktop(backend="win32").windows(process=pid)
                 if w.window_text().startswith(prefix)), None)


def window(pid, prefix):
    win = wait(lambda: native(pid, prefix), prefix)
    return Desktop(backend="uia").window(handle=win.handle).wrapper_object()


def control(win, name=None, *, key=None, kind=None):
    def lookup():
        return next((c for c in win.descendants(control_type=kind)
                     if (key is None or c.element_info.automation_id.rsplit(".", 1)[-1] == key)
                     and (name is None or c.element_info.name == name)), None)
    return wait(lookup, key or name)


def click(win, name=None, *, key=None, kind="Button"):
    button = control(win, name, key=key, kind=kind)
    wait(button.is_enabled, key or name)
    button.click_input()


def edit(win, key=None, value="", *, name=None):
    element = control(win, name, key=key, kind="Edit")
    element.set_edit_text(value)
    assert element.get_value() == value, key or name


def dropdown(win, key, index):
    combo = control(win, key=key, kind="ComboBox")
    combo.click_input()
    keyboard.send_keys("{HOME}" + "{DOWN}" * index + "{ENTER}")


def image(win, folder, name):
    sleep(.3)
    win.capture_as_image().save(folder / f"{name}.png")


def show_name(win, substring):
    return any(substring in c.element_info.name for c in win.descendants())


def row(db, query, args=()):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute(query, args).fetchone()


def result_rows(db, run):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        return conn.execute(
            "SELECT kind,data_json,source_url FROM records WHERE run_id=? ORDER BY id", (run,),
        ).fetchall()


def visit_order(db, run):
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
        urls = conn.execute(
            """SELECT u.normalized_url FROM run_logs AS l JOIN crawl_urls AS u
               ON l.run_id=u.run_id AND l.url_id=u.id
               WHERE l.run_id=? AND l.event_code='PAGE_REQUEST_STARTED' ORDER BY l.id""", (run,),
        )
        return [urlsplit(url).path for url, in urls]


def helpers(program):
    script = 'Get-CimInstance Win32_Process -Filter "Name=\'QtWebEngineProcess.exe\'" | Select-Object -ExpandProperty ExecutablePath'
    output = subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-Command", script], creationflags=subprocess.CREATE_NO_WINDOW,
        text=True, encoding="mbcs", errors="replace",
    )
    return [path for path in output.splitlines() if "QtWebEngineProcess.exe" in path
            and Path(path).resolve().is_relative_to(program)]


def program_start(program, working, database):
    environment = {key: val for key, val in os.environ.items()
                   if not key.upper().startswith(("QT", "PYTHON", "PYSIDE", "VIRTUAL_ENV"))}
    system = Path(environment["SYSTEMROOT"])
    environment["PATH"] = os.pathsep.join(map(str, (system / "System32", system)))
    return subprocess.Popen(
        [str(program / "SpiderLab.exe"), "--db", str(database), "--local-demo"],
        cwd=working, env=environment,
    )


def visible_windows(pid):
    windows = []

    def collect(hwnd, _):
        if win32gui.IsWindowVisible(hwnd) and win32process.GetWindowThreadProcessId(hwnd)[1] == pid:
            windows.append((hwnd, win32gui.GetWindowText(hwnd)))
        return True

    win32gui.EnumWindows(collect, None)
    return windows


def program_close(process):
    if process.poll() is None:
        if main := next((hwnd for hwnd, title in visible_windows(process.pid) if title == "SpiderLab"), None):
            win32gui.PostMessage(main, win32con.WM_SYSCOMMAND, win32con.SC_CLOSE, 0)
        else:
            for hwnd, title in visible_windows(process.pid):
                if title:
                    win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        try:
            process.wait(timeout=18)
        except subprocess.TimeoutExpired:
            print("Windows after close request:", visible_windows(process.pid), flush=True)
            process.terminate()
            process.wait(timeout=10)
            raise AssertionError("打包程序未能正常退出")
    assert process.returncode == 0


def task_form(process, main, name, seed, *, depth="3", pages="12", custom=False, dfs=False):
    click(main, key="newTask")
    form = window(process.pid, "新建任务")
    name_field = control(form, key="name", kind="Edit")
    name_field.click_input()
    keyboard.send_keys(name, with_spaces=True, vk_packet=True)
    wait(lambda: name_field.get_value() == name, "键盘输入任务名称")
    edit(form, "seed_url", seed)
    edit(form, "max_depth", depth)
    edit(form, "max_pages", pages)
    edit(form, "request_interval_ms", "1000")
    edit(form, "max_retries", "0")
    if dfs:
        dropdown(form, "strategy", 1)
    if custom:
        dropdown(form, "collectionMode", 1)
    return form


def save_task(process, form, db, name):
    click(form, key="saveTask")
    wait(lambda: not native(process.pid, "新建任务"), "任务已保存")
    return wait(lambda: row(db, "SELECT id FROM tasks WHERE name=?", (name,)), name)[0]


def task_action(main, caption, action):
    click(main, key="nav_tasks")
    edit(main, "taskSearch", caption)
    sleep(.35)  # Let the real search timer update the task table.
    labels = {"start": "启动", "history": "历史", "edit": "编辑", "delete": "删除"}
    label = labels[action] + "任务 " + caption
    buttons = main.descendants(control_type="Button")
    if matched := next((item for item in buttons if item.element_info.name == label), None):
        matched.click_input()
        return
    # Qt's virtual table accessibility provider can omit index widgets.
    # Search leaves one visible row, so click its real operation-cell hitbox.
    rect = control(main, key="tasksTable").rectangle()
    scale = ctypes.windll.user32.GetDpiForWindow(main.handle) / 96
    column = ("start", "history", "edit", "delete").index(action)
    x = rect.right - round((206 - 55 * column) * scale)
    y = rect.top + round(67 * scale)
    mouse.click(coords=(x, y))


def start_run(main, db, task, caption):
    task_action(main, caption, "start")
    return wait(lambda: row(db, "SELECT MAX(id) FROM task_runs WHERE task_id=?", (task,))[0], "正式运行已启动")


def end_run(db, run, reason):
    state = wait(lambda: (record if (record := row(
        db, "SELECT status,finish_reason FROM task_runs WHERE id=?", (run,)
    ))[1] else None), "正式运行结束")
    assert state[1] == reason, state
    return state


def file_dialog(pid, prefix, destination):
    dialog = window(pid, prefix)
    fields = [ctrl for ctrl in dialog.descendants(control_type="Edit") if ctrl.element_info.automation_id == "1001"]
    if fields:
        fields[0].set_focus()
        fields[0].set_edit_text(str(destination))
    else:
        keyboard.send_keys("%n")
        keyboard.send_keys(str(destination), with_spaces=True, vk_packet=True)
    keyboard.send_keys("{ENTER}")
    wait(lambda: not native(pid, prefix), "文件对话框关闭")


def visual_rules(process, editor, evidence, program):
    click(editor, key="openVisualDesigner")
    designer = window(process.pid, "可视化规则设计器")
    click(designer, key="loadSnapshot")
    wait(lambda: control(designer, key="applyVisualRules", kind="Button").is_enabled(), "WebEngine 快照显示")
    assert helpers(program), "WebEngine 辅助进程未启动"
    gallery = designer.rectangle()
    for heading, value, y in (("名称", "河道水文记录", .51), ("年份", "1934", .57)):
        # These are mouse positions on the unchanged visual_catalog fixture.
        mouse.click(coords=(gallery.left + int(gallery.width() * .092), gallery.top + int(gallery.height() * y)))
        wait(lambda: show_name(designer, value), "已选取 " + value)
        edit(designer, value=heading, name="字段名称")
        click(designer, "写入字段")
    click(designer, "推荐容器")
    click(designer, "应用候选")
    edit(designer, value="li.next > a", name="链接发现")
    mouse.scroll(coords=(gallery.left + int(gallery.width() * .82), gallery.top + int(gallery.height() * .82)), wheel_dist=-7)
    control(designer, "验证当前规则", kind="Button").invoke()
    sleep(.5)
    image(designer, evidence, "exe-visual-rules")
    print("Designer status", [c.element_info.name for c in designer.descendants(control_type="Text")
                              if any(t in c.element_info.name for t in ("提取", "错误", "验证", "容器"))], flush=True)
    wait(lambda: show_name(designer, "实际提取 3 条"), "设计器真实提取")
    image(designer, evidence, "exe-visual-rules")
    click(designer, key="applyVisualRules")
    wait(lambda: not native(process.pid, "可视化规则设计器"), "规则已回填")


def migrate(program, working, evidence):
    source = working / "旧版测试.sqlite3"
    with closing(sqlite3.connect(source)) as conn:
        conn.executescript((ROOT / "tests/schema_v2.sql").read_text(encoding="utf-8"))
    before = source.read_bytes()
    target = working / "升级副本.sqlite3"
    process = program_start(program, working, source)
    try:
        prompt = window(process.pid, "无法打开任务数据库")
        click(prompt, "备份并升级")
        file_dialog(process.pid, "选择升级副本位置", target)
        confirm = window(process.pid, "升级数据库 · SpiderLab")
        click(confirm, "备份并升级")
        main = window(process.pid, "SpiderLab")
        assert row(target, "PRAGMA user_version") == (3,)
        backup = target.with_name(target.name + ".v2-backup")
        assert row(backup, "PRAGMA user_version") == (2,) and source.read_bytes() == before
        image(main, evidence, "exe-upgraded")
    finally:
        program_close(process)


def exercise(program, working, evidence):
    catalog = (ROOT / "tests/fixtures/visual_catalog.html").read_text(encoding="utf-8")
    next_page = (catalog.replace("河道水文记录", "第二页水文记录").replace("石桥勘察笔记", "第二页石桥笔记")
                 .replace("道路修缮清册", "第二页修缮清册").replace('class="next"', 'class="end"'))
    routes = {**article_site(), "/catalog": html(catalog), "/edition/index-2.html": html(next_page),
              "/stop-a": html('<title>停止前已保存</title><a href="/stop-b">下一页</a>'),
              "/stop-b": Reply(body=b"<title>In flight</title>", delay=2.5)}
    db = working / "独立测试数据库.sqlite3"
    evidence.mkdir(parents=True, exist_ok=True)
    facts = {}
    with site(routes) as server:
        process = program_start(program, working, db)
        try:
            main = window(process.pid, "SpiderLab")
            assert row(db, "PRAGMA user_version") == (3,)
            dll = subprocess.check_output(
                ["powershell.exe", "-NoProfile", "-Command",
                 f"(Get-Process -Id {process.pid}).Modules | Where-Object ModuleName -CEQ python311.dll | Select-Object -ExpandProperty FileName"],
                creationflags=subprocess.CREATE_NO_WINDOW, text=True, encoding="mbcs",
            ).strip()
            assert Path(dll).resolve().is_relative_to(program)
            facts["bundled_python"] = str(Path(dll).relative_to(program)).replace(chr(92), "/")
            print("First launch: schema 3, Python DLL from package", flush=True)
            facts["main_window_dpi"] = ctypes.windll.user32.GetDpiForWindow(main.handle)
            assert facts["main_window_dpi"] >= 96
            facts["main_window_width_px"] = main.rectangle().width()
            image(main, evidence, "exe-first-launch")
            caption = "可视化采集"
            editor = task_form(process, main, caption, server.origin + "/catalog", depth="1", pages="2", custom=True)
            visual_rules(process, editor, evidence, program)
            print("Designer applied", flush=True)
            wait(lambda: not helpers(program), "释放快照辅助进程")
            task = save_task(process, editor, db, caption)
            facts["chinese_keyboard_text_saved"] = caption
            run = start_run(main, db, task, caption)
            assert end_run(db, run, "MAX_PAGES")[0] == "COMPLETED"
            custom_rows = result_rows(db, run)
            assert len(custom_rows) == 6 and all(kind == "custom" for kind, _, _ in custom_rows)
            assert Counter(urlsplit(source).path for _, _, source in custom_rows) == {"/catalog": 3, "/edition/index-2.html": 3}
            assert json.loads(custom_rows[0][1]) == {"名称": "河道水文记录", "年份": "1934"}
            click(main, "查看结果")
            export = working / "桌面导出.csv"
            click(main, "导出 CSV")
            file_dialog(process.pid, "导出当前筛选结果", export)
            wait(export.exists, "CSV 已生成")
            with export.open(encoding="utf-8-sig", newline="") as file:
                rows = list(csv.DictReader(file))
            assert export.read_bytes().startswith(b"\xef\xbb\xbf") and len(rows) == 6
            assert rows == [{**{key: value or "" for key, value in json.loads(fields).items()},
                             "source_url": source} for _, fields, source in custom_rows]
            image(main, evidence, "exe-data")
            facts["custom"] = {"records": len(rows), "visits": visit_order(db, run), "status": "COMPLETED"}
            print("Custom + CSV", facts["custom"], flush=True)

            experiments = {}
            for strategy, expected in (("BFS", ["/A", "/B", "/C", "/D", "/E", "/F"]),
                                       ("DFS", ["/A", "/B", "/D", "/E", "/C", "/F"])):
                click(main, key="nav_tasks")
                title = strategy + " 验收"
                form = task_form(process, main, title, server.origin + "/A", dfs=strategy == "DFS")
                task_id = save_task(process, form, db, title)
                run_id = start_run(main, db, task_id, title)
                assert end_run(db, run_id, "QUEUE_EMPTY")[0] == "COMPLETED"
                assert visit_order(db, run_id) == expected
                articles = result_rows(db, run_id)
                assert len(articles) == 2 and all(kind == "article" for kind, _, _ in articles)
                assert row(db, "SELECT COUNT(*) FROM pdf_links WHERE run_id=?", (run_id,)) == (1,)
                experiments[strategy] = (task_id, run_id, title)
                facts[strategy] = {"run": run_id, "visits": expected, "articles": len(articles), "pdf": 1}
                print(strategy, facts[strategy], flush=True)

            click(main, key="openAnalysis")
            analysis = window(process.pid, "访问分析")
            for _ in range(3):
                click(analysis, key="replayNext")
            wait(lambda: show_name(analysis, "/D") or show_name(analysis, "第 3 / 6"), "DFS 访问回放")
            image(analysis, evidence, "exe-analysis")
            click(analysis, "运行对比", kind="TabItem")
            dropdown(analysis, "comparisonTask", 1)
            wait(lambda: show_name(analysis, "采集配置一致"), "BFS 与 DFS 比较")
            image(analysis, evidence, "exe-comparison")
            facts["gui_comparison_and_replay"] = True
            click(analysis, "关闭")
            wait(lambda: not native(process.pid, "访问分析"), "关闭访问分析")
            print("GUI comparison and replay checked", flush=True)

            click(main, key="nav_tasks")
            stop_title = "停止验收"
            editor = task_form(process, main, stop_title, server.origin + "/stop-a")
            stop_task = save_task(process, editor, db, stop_title)
            stopped = start_run(main, db, stop_task, stop_title)
            wait(lambda: "/stop-b" in server.paths, "请求在途")
            click(main, key="stopRun")
            assert end_run(db, stopped, "USER_STOP")[0] == "STOPPED"
            assert len(result_rows(db, stopped)) == 1
            image(main, evidence, "exe-stopped")
            facts["stop"] = {"status": "STOPPED", "saved": len(result_rows(db, stopped))}

            task_id, run_id, title = experiments["BFS"]
            snapshot = row(db, "SELECT config_json FROM task_runs WHERE id=?", (run_id,))
            click(main, key="nav_tasks")
            task_action(main, title, "edit")
            editor = window(process.pid, "编辑任务")
            renamed = "BFS 已编辑"
            edit(editor, "name", renamed)
            click(editor, key="saveTask")
            wait(lambda: row(db, "SELECT name FROM tasks WHERE id=?", (task_id,)) == (renamed,), "修改任务")
            assert row(db, "SELECT config_json FROM task_runs WHERE id=?", (run_id,)) == snapshot
            task_action(main, stop_title, "delete")
            confirm = window(process.pid, "删除任务")
            click(confirm, key="confirmDelete")
            wait(lambda: row(db, "SELECT id FROM tasks WHERE id=?", (stop_task,)) is None, "删除测试任务")
            assert row(db, "SELECT id FROM task_runs WHERE id=?", (stopped,)) is None
            assert row(db, "SELECT id FROM task_runs WHERE id=?", (run_id,)) == (run_id,)
            facts["history_snapshot_preserved"] = True
            print("Stop, edit and delete checked", flush=True)
        finally:
            program_close(process)
        process = program_start(program, working, db)
        try:
            main = window(process.pid, "SpiderLab")
            task_action(main, renamed, "history")
            wait(lambda: show_name(main, f"#{run_id}"), "重启后载入历史")
            assert len(result_rows(db, run_id)) == 2
            native_main = native(process.pid, "SpiderLab")
            native_main.move_window(width=1020, height=820, repaint=True)
            click(main, key="nav_tasks")
            assert control(main, key="tasksTable").rectangle().width() < 1000
            facts["narrow_window_width_px"] = main.rectangle().width()
            image(main, evidence, "exe-narrow")
        finally:
            program_close(process)
        facts["requests"] = server.paths
    assert row(db, "PRAGMA integrity_check") == ("ok",)
    assert row(db, "PRAGMA foreign_key_check") is None
    wait(lambda: not helpers(program), "退出后释放 WebEngine 辅助进程")
    facts.update(restart=True, v3_integrity=True, webengine_helpers_remaining=0)
    migrate(program, working, evidence)
    facts["v2_backup_and_v3_copy"] = True
    return facts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("zip", type=Path)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    with args.zip.open("rb") as payload:
        digest = hashlib.file_digest(payload, "sha256").hexdigest()
    assert digest == args.zip.with_suffix(".zip.sha256").read_text().split()[0]
    with TemporaryDirectory(prefix="SpiderLab-中文发布验收-") as folder:
        working = Path(folder)
        with ZipFile(args.zip) as package:
            assert package.testzip() is None
            assert all(not Path(item).is_absolute() and ".." not in Path(item).parts for item in package.namelist())
            package.extractall(working / "解压程序")
        program = working / "解压程序" / args.zip.stem
        facts = exercise(program, working, args.evidence.resolve())
    facts["sha256"] = digest
    (args.evidence / "verification.json").write_text(json.dumps(facts, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(facts, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
