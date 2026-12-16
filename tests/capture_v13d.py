"""Capture native analysis windows and exact HTTP observations from the fixture."""

from dataclasses import asdict
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from capture_v13b import capture
from database.analysis import differing_settings
from database.connection import Database
from gui_wait import close_window, wait_for
from http_fixture import site
from services.tasks import TaskService
from test_analysis import EXPECTED, comparison_routes, start_experiment_run, visit_paths
from ui.theme import apply_theme
from ui.window import MainWindow


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)
    with TemporaryDirectory() as folder, site(comparison_routes()) as server:
        database = Database(Path(folder) / "comparison.sqlite3")
        database.initialize()
        tasks = TaskService(database)
        histories = {}
        observations = {}
        for strategy, expected in EXPECTED.items():
            offset = len(server.visits)
            run = start_experiment_run(tasks, database, server.origin, strategy)
            requests = server.visits[offset:]
            if visit_paths(run) != expected or [request.path for request in requests] != ["/robots.txt", *expected]:
                raise AssertionError(f"{strategy} 实际请求与分析顺序不一致")
            histories[strategy] = run
            observations[strategy] = {
                "report": asdict(run.report),
                "snapshot": asdict(run.snapshot),
                "depth_counts": [{"depth": depth, "discovered": discovered, "attempted": attempted}
                                 for depth, discovered, attempted in run.depth_counts],
                "nodes": [asdict(node) for node in run.nodes],
                "first_request_order": [{"rank": rank, "url_id": node.id, "url": node.url}
                                        for rank, node in enumerate(run.visits, 1)],
                "fixture_http_log": [{"path": request.path, "seconds_since_first": request.time - requests[0].time}
                                     for request in requests],
                "seconds": run.seconds,
                "order_source": run.evidence,
                "unknown_visit_count": run.unknown_visits,
            }
            print(strategy, visit_paths(run), f"{run.seconds:.3f}s", run.report.stats, flush=True)

        bfs, dfs = histories.values()
        different = differing_settings(bfs.snapshot, dfs.snapshot)
        if different:
            raise AssertionError(different)
        total_requests = len(server.visits)
        window = MainWindow(tasks, database.path, visual_test=True, mode="LOCAL_DEMO")
        window.show()
        try:
            window.show_page("runs", bfs.report.task_id, bfs.report.run_id)
            wait_for(lambda: window.monitor.analysis_button.isEnabled(), "分析入口")
            window.monitor.analysis_button.click()
            dialog = window.analysis
            wait_for(lambda: dialog.tree.run is not None and dialog.tree.run.report.run_id == bfs.report.run_id,
                     "关系树加载完成")
            capture(dialog, out / "discovery-tree.png")
            dialog.tree.step.setValue(3)
            wait_for(lambda: server.origin + "/C" in dialog.tree.details.toPlainText(), "第 3 步")
            capture(dialog, out / "replay.png")
            dialog.tabs.setCurrentIndex(1)
            compare = dialog.comparison
            wait_for(lambda: compare.picker.task.findData(dfs.report.task_id) >= 0, "对比任务选择")
            compare.picker.task.setCurrentIndex(compare.picker.task.findData(dfs.report.task_id))
            wait_for(lambda: compare.sequence.rowCount() == len(EXPECTED["DFS"]), "对比数据")
            capture(dialog, out / "bfs-dfs-comparison.png")
            dialog.reject()
        finally:
            close_window(window)
        if len(server.visits) != total_requests:
            raise AssertionError("历史分析发起了网络请求")
        payload = {
            "fixture": "tests/test_analysis.py comparison_routes",
            "differing_settings_except_strategy": different,
            "extra_http_requests_during_analysis": len(server.visits) - total_requests,
            "runs": observations,
        }
        (out / "experiment.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "evidence" / "v1.3-d")
