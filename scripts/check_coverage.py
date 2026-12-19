"""Offline checks against the enumerated draw counts and the real suggestion controls."""
from fractions import Fraction
import json
from math import comb
import os
from pathlib import Path
from random import Random
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from app import coverage
from app.domain import Ticket, validate_ticket
from app.evaluation import evaluate
from app.rules import get_rule
from app.ui import Desktop
from check_ai_methods import history
from check_preferences import wait_idle


MAIN_WINS = {
    "mega": [194130, 387860, 581190, 774120, 966650, 1158780, 1350510, 1532004,
             1703516, 1875065, 2046335, 2216520],
    "power": [386415, 772430, 1158045, 1543260, 1928075, 2312490, 2696505, 3080120,
              3463335, 3824778, 4181900, 4538809],
    "lotto": [4501, 9002, 13503, 18004, 22505, 27006, 31507, 35828, 40149, 44470, 48791, 53112],
}


def check_verification(w):
    w.set_analysis_window(6)
    for game in MAIN_WINS:
        w.game.setCurrentIndex(w.game.findData(game))
        w.method.setCurrentIndex(w.method.findData(coverage.EXACT))
        w.count.setValue(3)
        assert w.verify_method.currentData() == coverage.EXACT and w.verify_count.value() == 3
        w.verify_run_button.click()
        assert w.worker is None and "ít nhất một kỳ" in w.notice.text()
        draws = history(w.rule, 8)
        w.store.add_draws(w.rule, draws)
        w.refresh()
        for method in coverage.METHOD_LABELS:
            index = w.verify_method.findData(method)
            assert index >= 0
            w.verify_method.setCurrentIndex(index)
            assert w.method.currentData() == method
            w.verify_count.setValue(12 if game == "lotto" else 4)
            assert w.count.value() == w.verify_count.value()
            assert w.verify_adjustment.isHidden() and "6" in w.verify_requirements.text()
            w.verify_run_button.click()
            assert w.worker and not w.verify_count.isEnabled()
            wait_idle(w)
            report = w.store.reports()[0]
            assert report["manifest"]["config"]["method"] == method
            assert report["status"] == "completed" and report["tested_draws"] == 6
            assert report["manifest"]["warmup"] == 0
            assert report["manifest"]["config"]["baseline_runs"] == 200
            assert not report["stale"]
            wins = 0
            for row, draw in zip(report["rows"], draws[-6:], strict=True):
                assert row["target_draw_id"] == draw.draw_id
                assert len(row["tickets"]) == w.verify_count.value()
                tickets = [Ticket(game, w.rule.mode_id, w.rule.rule_version, s) for s in row["tickets"]]
                wins += any(evaluate(w.rule, t, draw).prize_tiers for t in tickets)
            assert report["summary"]["development"]["strategy_win_rate"] == wins / 6
            if game == "lotto":
                assert wins == 6
            assert w.report_table.rowCount() == 2
            w.apply_language("en")
            assert "draws" in w.report_detail.text() and "kỳ" not in w.verify_requirements.text()
            w.apply_language("vi")
        assert len(w.store.list_draws(w.rule)) == 8
        config = report["manifest"]["config"]
        partial = coverage.backtest(w.rule, draws[-2:], config, cancel=lambda: False)
        assert partial["rows"] == report["rows"][-2:]
    w.verify_method.setCurrentIndex(w.verify_method.findData(coverage.MONTE_CARLO))
    w.verify_run_button.click()
    w.cancel_button.click()
    wait_idle(w)
    assert w.store.reports()[0]["status"] == "incomplete"
    assert w.verify_count.isEnabled()
    w.game.setCurrentIndex(w.game.findData("keno"))
    assert w.verify_count.isHidden()
    assert all(w.verify_method.findData(m) < 0 for m in coverage.METHOD_LABELS)


def main():
    for game, wins in MAIN_WINS.items():
        rule = get_rule(game)
        for count, favorable in enumerate(wins, 1):
            result = coverage.generate(rule, count, coverage.EXACT, Random(42))
            tickets = result["tickets"]
            assert len(tickets) == count
            for ticket in tickets:
                validate_ticket(rule, ticket)
            main_rate = Fraction(favorable, comb(rule.population, rule.selected))
            rate = main_rate
            if game == "lotto":
                assert len({t.selections["special"] for t in tickets}) == count
                rate += (1 - rate) * Fraction(count, 12)
            assert result["probability"] == rate, (game, count, result["probability"], rate)
            assert rate >= result["baseline"]
        sample = coverage.generate(rule, 8, coverage.MONTE_CARLO, Random(42))
        assert abs(sample["hits"] / coverage.TRIALS - sample["probability"]) < .01
    for game, count in (("mega", 0), ("power", 13), ("keno", 4)):
        try:
            coverage.generate(get_rule(game), count, coverage.EXACT, Random(42))
        except ValueError:
            continue
        raise AssertionError((game, count))

    app = QApplication.instance() or QApplication([])
    with TemporaryDirectory() as folder:
        w = Desktop(Path(folder)/"history.sqlite3", Path(folder)/"config.json")
        try:
            for game in MAIN_WINS:
                w.game.setCurrentIndex(w.game.findData(game))
                for method in coverage.METHOD_LABELS:
                    index = w.method.findData(method)
                    assert index >= 0
                    w.method.setCurrentIndex(index)
                    assert w.count.maximum() == 12 and w.count.minimum() == 1
                    w.count.setValue(4)
                    w.suggest_button.click()
                    wait_idle(w)
                    assert w.generated[1] == method and w.suggestion_table.rowCount() == 4
                    assert w.spread_button.isHidden() and w.save_button.isEnabled()
                    w.target.setText("01234")
                    w.save_generated()
                    assert sum(s["method"] == method for s in w.store.suggestions(w.rule)) == 4
                    assert not w.store.list_draws(w.rule)
                    w.apply_language("en")
                    assert "any prize" in w.explanation.toPlainText().lower()
                    if method == coverage.MONTE_CARLO:
                        assert "Selection simulation" in w.explanation.toPlainText()
                    w.apply_language("vi")
                    if method == coverage.EXACT:
                        w.run_simulation()
                        wait_idle(w)
                        report = json.loads(w.report.toPlainText())
                        assert report["ticket"] == w.generated[2][0].selections and report["completed_trials"] == 10000
                    w.clear_generated()
                    assert not w.generated and not w.save_button.isEnabled() and w.group_rate.isHidden()
            w.count.setValue(12)
            w.suggest_button.click()
            assert "100.0000%" in w.group_rate.text() and "12 số đặc biệt" in w.group_rate.text()
            w.method.setCurrentIndex(w.method.findData(coverage.MONTE_CARLO))
            w.suggest_button.click()
            assert w.worker and not w.count.isEnabled()
            w.cancel_button.click()
            wait_idle(w)
            assert w.generated is None and w.count.isEnabled()
            for game in ("keno", "max3d", "max3dpro", "bingo18"):
                w.game.setCurrentIndex(w.game.findData(game))
                assert all(w.method.findData(m) == -1 for m in coverage.METHOD_LABELS)
            check_verification(w)
        finally:
            w.close()


if __name__ == "__main__":
    main()
