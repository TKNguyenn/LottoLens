"""Choose and test groups of tickets for at least one prize in a single fair draw."""
from dataclasses import asdict
from fractions import Fraction
from itertools import combinations
from math import comb
from random import Random

from . import __version__
from .domain import Ticket, aware_time, snapshot_hash, validate_draw, validate_ticket
from .evaluation import evaluate
from .four_sets import BASELINES, GAMES
from .sources import CancelledError

MONTE_CARLO = "coverage_monte_carlo_v1"
EXACT = "coverage_exact_v1"
METHOD_LABELS = {MONTE_CARLO: "Monte Carlo", EXACT: "Tối ưu xác suất chính xác"}
MAX_COUNT = 12
TRIALS = 50_000


def _layouts(n, k, count):
    # Each edge assigns one shared number to exactly two tickets.
    required = max(0, count * k - n)
    left = count // 2
    right = count - left
    balanced = [(i, left + (i + shift) % right) for shift in range(right) for i in range(left)]
    packed = [(i, j) for j in range(count) for i in range(j)]
    candidates = [(balanced, required), (packed, required)]
    if count > 1:
        candidates.append((balanced, min(required + left, left * min(k, right))))
    layouts = []
    for pairs, needed in candidates:
        rows = [set() for _ in range(count)]
        number = 0
        for a, b in pairs:
            if number == needed:
                break
            if len(rows[a]) < k and len(rows[b]) < k:
                rows[a].add(number)
                rows[b].add(number)
                number += 1
        if number != needed:
            continue
        for row in rows:
            end = number + k - len(row)
            row.update(range(number, end))
            number = end
        if rows not in layouts:
            layouts.append(rows)
    return layouts


def _main_wins(rows, n, k, single):
    # Inclusion-exclusion for these layouts only: a pair shares at most one ball.
    edges = {(a, b) for a, b in combinations(range(len(rows)), 2) if rows[a] & rows[b]}
    wins = len(rows) * single
    if k == 5:
        # Two winners require their shared ball and two of four others each.
        return wins - len(edges) * comb(4, 2) ** 2
    # Six draws: disjoint winners need 3+3. With one shared number, count
    # 3+3 without it, or 2+2+an outsider, 2+3 or 3+2 with it.
    wins -= (comb(len(rows), 2) - len(edges)) * comb(6, 3) ** 2
    wins -= len(edges) * (100 + 100 * (n - 11) + 200)
    # Three winners require a triangle and one of four other balls per ticket.
    # Four require all six edges. Each drawn ball counts at most twice.
    for size, correction in ((3, 4**3), (4, -1)):
        for group in combinations(range(len(rows)), size):
            if all(pair in edges for pair in combinations(group, 2)):
                wins += correction
    return wins


def _simulate(layouts, rule, count, rng, cancel, progress):
    masks = [[sum(1 << x for x in row) for row in rows] for rows in layouts]
    hits = [0] * len(layouts)
    balls = range(rule.population)
    for trial in range(TRIALS):
        if trial % 500 == 0:
            if cancel():
                raise CancelledError("Đã hủy mô phỏng.")
            progress(trial, TRIALS)
        draw = sum(1 << x for x in rng.sample(balls, rule.drawn))
        special = rule.game_id == "lotto" and rng.randrange(rule.special_max) < count
        for index, group in enumerate(masks):
            if special or any((draw & ticket).bit_count() >= 3 for ticket in group):
                hits[index] += 1
    progress(TRIALS, TRIALS)
    return hits


def _plan(rule, count, method, rng, cancel, progress):
    if rule.game_id not in GAMES or method not in METHOD_LABELS or type(count) is not int or not 1 <= count <= MAX_COUNT:
        raise ValueError("Chọn từ 1 đến 12 bộ Mega, Power hoặc Lotto.")
    n, k = rule.population, rule.selected
    total = comb(n, k)
    single = sum(comb(k, h) * comb(n - k, k - h) for h in range(3, k + 1))
    layouts = _layouts(n, k, count)
    result = {}
    if method == MONTE_CARLO:
        scores = _simulate(layouts, rule, count, rng, cancel, progress)
        rows = layouts[scores.index(max(scores))]
        result["hits"] = max(scores)
    else:
        rows = max(layouts, key=lambda group: _main_wins(group, n, k, single))

    rate = Fraction(_main_wins(rows, n, k, single), total)
    losing = total - single
    if rule.game_id == "lotto":
        rate += (1 - rate) * Fraction(count, rule.special_max)
        total *= rule.special_max
        losing *= rule.special_max - 1
    baseline = 1 - Fraction(comb(losing, count), comb(total, count))
    return rows, dict(result, probability=rate, baseline=baseline)


def _tickets(rule, rows, rng):
    # Relabel only after selection so simulated draws cannot favor specific numbers.
    numbers = rng.sample(range(1, rule.population + 1), rule.population)
    if rule.game_id == "lotto":
        specials = rng.sample(range(1, rule.special_max + 1), len(rows))
    tickets = []
    for index, row in enumerate(rows):
        selections = {"main": sorted(numbers[x] for x in row)}
        if rule.game_id == "lotto":
            selections["special"] = specials[index]
        ticket = Ticket(rule.game_id, rule.mode_id, rule.rule_version, selections, cost_vnd=rule.price_vnd)
        validate_ticket(rule, ticket)
        tickets.append(ticket)
    return tickets


def generate(rule, count, method, rng, cancel=lambda: False, progress=lambda *_: None):
    rows, result = _plan(rule, count, method, rng, cancel, progress)
    return dict(result, tickets=_tickets(rule, rows, rng))


def _random_group_wins(rule, draw, count, rng):
    population = range(1, rule.population + 1)
    winning = set(draw.payload["main"])
    group = set()
    while len(group) < count:
        main = tuple(sorted(rng.sample(population, rule.selected)))
        special = rng.randint(1, rule.special_max) if rule.game_id == "lotto" else None
        if len(winning.intersection(main)) >= 3 or (special is not None and special == draw.payload["special"]):
            return True
        group.add((main, special))
    return False


def backtest(rule, draws, config, cancel=lambda: False, progress=lambda *_: None):
    count, method, seed = config["tickets_per_draw"], config["method"], config["seed"]
    if type(config["history_window"]) is not int or not 1 <= config["history_window"] <= 2000:
        raise ValueError("Số kỳ phân tích phải là số nguyên từ 1 đến 2000.")
    ordered = sorted(draws, key=lambda d: (aware_time(d.draw_at_utc), int(d.draw_id) if d.draw_id.isdecimal() else 0, d.draw_id))
    if not ordered:
        raise ValueError("Cần ít nhất một kỳ đã lưu để đối chiếu.")
    for draw in ordered:
        validate_draw(rule, draw)
    if len({d.draw_id for d in ordered}) != len(ordered):
        raise ValueError("Backtest chứa kỳ trùng; chỉ dùng một revision mỗi kỳ.")
    selected = ordered[-config["history_window"]:]
    records = [asdict(d) for d in selected]
    snapshot = {"rule": asdict(rule), "draws": records, "hash": snapshot_hash(asdict(rule), records)}
    manifest = {"game_id": rule.game_id, "mode_id": rule.mode_id, "rule_version": rule.rule_version,
                "config": {**config, "baseline_runs": BASELINES}, "input_snapshot": snapshot,
                "app_version": __version__, "warmup": 0}
    rows = []
    report = {"kind": "group_coverage", "manifest": manifest, "rows": rows, "tested_draws": 0,
              "status": "incomplete", "summary": {}, "tickets_per_draw": count,
              "conclusion": "Kết quả chỉ mô tả các kỳ đã thử, chưa chứng minh lợi thế ở kỳ tiếp theo."}
    # One layout is selected without history. Each draw gets fresh, reproducible labels.
    try:
        layout, stats = _plan(rule, count, method, Random(seed), cancel, lambda *_: None)
    except CancelledError:
        return report
    if method == MONTE_CARLO:
        manifest["config"]["trials"] = TRIALS
    report["theory"] = {"strategy": float(stats["probability"]), "random": float(stats["baseline"])}
    progress(0, len(selected))
    for draw in selected:
        if cancel():
            break
        key = f"{seed}/{rule.game_id}/{draw.draw_id}"
        tickets = _tickets(rule, layout, Random("group/" + key))
        wins = sum(bool(evaluate(rule, t, draw).prize_tiers) for t in tickets)
        rng = Random("baseline/" + key)
        random_hits = sum(_random_group_wins(rule, draw, count, rng) for _ in range(BASELINES))
        rows.append({"target_draw_id": draw.draw_id, "draw_at_utc": draw.draw_at_utc,
                     "tickets": [t.selections for t in tickets], "strategy_wins": wins,
                     "baseline_groups_won": random_hits})
        progress(len(rows), len(selected))
    tested = len(rows)
    report["tested_draws"] = tested
    if tested:
        rate = sum(row["strategy_wins"] > 0 for row in rows) / tested
        baseline = sum(row["baseline_groups_won"] for row in rows) / (tested * BASELINES)
        report["summary"]["development"] = {"draws": tested, "strategy_win_rate": rate,
            "baseline_mean_win_rate": baseline, "difference": rate - baseline}
    if tested == len(selected):
        report["status"] = "completed"
    return report
