"""Offline checks for four-ticket comparison, cutoff and the desktop controls."""
import os
from pathlib import Path
from random import Random
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from app import four_sets as f
from app.rules import get_rule
from app.ui import Desktop
from check_ai_methods import history
from check_preferences import wait_idle
from dataclasses import asdict


def main():
    for game in sorted(f.GAMES):
        rule = get_rule(game)
        draws = history(rule, 8)
        original = f.generate(rule, [], 4, "uniform_v1", Random(12))
        before = [t.selections.copy() for t in original]
        changed = f.diversify(rule, original, Random(10))
        seen = set().union(*(s["main"] for s in before))
        after = set().union(*(t.selections["main"] for t in changed))
        assert seen <= after and len(after) == 4*rule.selected
        assert before == [t.selections for t in original]
        assert sum(len(set(a["main"])-set(b.selections["main"])) for a,b in zip(before,changed)) == 4*rule.selected-len(seen)
        assert [s.get("special") for s in before] == [t.selections.get("special") for t in changed]
        records = [dict(method=f.AI_METHOD, target_draw_id=draws[-1].draw_id, ticket=asdict(t),
                        created_at_utc=draws[0].draw_at_utc) for t in original]
        report = f.compare_four(rule, list(reversed(draws)), 5, records=records)
        scores = report["scores"]
        assert len(scores)==3 and all(sum(s["random_counts"])==200 for s in scores)
        assert scores[-1]["saved_ai"] == f.best_match(original, set(draws[-1].payload["main"]))
        assert f.compare_four(rule, draws[:-1], 5)["scores"] == scores[:-1]
        records[0]["created_at_utc"] = draws[-1].draw_at_utc
        assert f.archived_four(rule, records, draws[-1]) is None
    app = QApplication.instance() or QApplication([])
    with TemporaryDirectory() as folder:
        w = Desktop(Path(folder)/"history.sqlite3", Path(folder)/"config.json")
        try:
            w.game.setCurrentIndex(w.game.findData("power"))
            w.store.add_draws(w.rule,history(w.rule,8))
            w.refresh(); w.set_analysis_window(5)
            for game in ("mega","lotto","power"):
                w.game.setCurrentIndex(w.game.findData(game))
                assert w.method.findData(f.METHOD) >= 0
            w.method.setCurrentIndex(w.method.findData(f.METHOD))
            assert w.count.minimum() == w.count.maximum() == 4
            w.suggest_button.click()
            assert w.generated[1] == f.METHOD and w.generated[4]["history_window"] == 5
            assert len(set().union(*(t.selections["main"] for t in w.generated[2]))) == 24
            w.game.setCurrentIndex(w.game.findData("keno"))
            assert w.method.findData(f.METHOD) == -1 and w.count.minimum() == 1
            w.game.setCurrentIndex(w.game.findData("power"))
            w.method.setCurrentIndex(w.method.findData("uniform_v1"))
            w.count.setValue(4); w.make_suggestions()
            assert not w.spread_button.isHidden()
            w.spread_button.click()
            assert w.generated[1]==f.METHOD and w.spread_button.isHidden()
            w.four_check.click(); wait_idle(w)
            assert w.report_table.rowCount()==3 and "3 kỳ đối chiếu" in w.report_detail.text()
            w.apply_language("en"); app.processEvents()
            assert "draws tested" in w.report_detail.text()
        finally:
            w.close()


if __name__ == "__main__":
    main()
