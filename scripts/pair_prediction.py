"""Experimental four-ticket predictor using only the 100 draws before its target."""

import argparse
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import timedelta, timezone
from itertools import combinations
from math import comb, sqrt
import os
from pathlib import Path
from random import Random
import sqlite3
from statistics import mean
from types import SimpleNamespace

from app.domain import Ticket, aware_time, validate_ticket
from app.evaluation import evaluate
from app.generation import _pick, generation_profile
from app.probability import probabilities
from app.rules import get_rule
from app.storage import Store

GAMES = ("mega", "power", "lotto")
WINDOW = 100


@dataclass
class Model:
    main_weights: list[float]
    special_weights: list[float]
    pair_factor: list[list[float]]


def fit(rule, history):
    if rule.game_id not in GAMES or len(history) != WINDOW:
        raise ValueError("Use exactly 100 draws for Mega, Power or Lotto.")
    profile = generation_profile(rule, history, "bayes90_v1", WINDOW)
    weights = [profile["main"][n]["model_rate"] for n in range(1, rule.population + 1)]
    counts = Counter(pair for draw in history for pair in combinations(sorted(draw.payload["main"]), 2))
    pair_factor = [[1.0] * (rule.population + 1) for _ in range(rule.population + 1)]
    # Adjust for drawing a fixed number of distinct balls and shrink sparse pair counts.
    correction = (rule.drawn - 1) * rule.population / (rule.drawn * (rule.population - 1))
    for a, b in combinations(range(1, rule.population + 1), 2):
        expected = WINDOW * correction * weights[a - 1] * weights[b - 1]
        pair_factor[a][b] = pair_factor[b][a] = sqrt((counts[a, b] + 5) / (expected + 5))
    special = [row["model_rate"] for row in profile["special"].values()]
    return Model(weights, special, pair_factor)


def four_tickets(rule, model, rng, *, use_pairs):
    tickets = []
    seen = set()
    for _ in range(400):
        numbers = list(range(1, rule.population + 1))
        weights = model.main_weights.copy()
        selected = []
        for index in range(rule.selected):
            number = _pick(numbers, weights, rng)
            offset = numbers.index(number)
            selected.append(numbers.pop(offset))
            weights.pop(offset)
            if use_pairs and index + 1 < rule.selected:
                factors = model.pair_factor[number]
                weights = [weight * factors[n] for n, weight in zip(numbers, weights)]
        main = tuple(sorted(selected))
        special = None
        selections = {"main": list(main)}
        if model.special_weights:
            special = _pick(range(1, rule.special_max + 1), model.special_weights, rng)
            selections["special"] = special
        key = (main, special)
        if key in seen:
            continue
        seen.add(key)
        ticket = Ticket(rule.game_id, rule.mode_id, rule.rule_version, selections, cost_vnd=rule.price_vnd)
        validate_ticket(rule, ticket)
        tickets.append(ticket)
        if len(tickets) == 4:
            return tickets
    raise RuntimeError("Could not generate four distinct tickets.")


def backtest(rule, draws, groups):
    if len(draws) <= WINDOW or groups < 1:
        raise ValueError("Backtesting needs more than 100 draws and at least one group per draw.")
    rows = []
    for index in range(WINDOW, len(draws)):
        draw = draws[index]
        model = fit(rule, draws[index - WINDOW:index])
        rates = []
        for use_pairs in (False, True):
            rng = Random(f"pair-v1/{rule.game_id}/{draw.draw_id}")
            wins = 0
            for _ in range(groups):
                tickets = four_tickets(rule, model, rng, use_pairs=use_pairs)
                wins += any(evaluate(rule, ticket, draw).prize_tiers for ticket in tickets)
            rates.append(wins / groups)
        rows.append((draw.draw_id, *rates))
    return rows


def load_draws(rule, databases):
    by_id = {}
    for path in databases:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            for draw in Store.list_draws(SimpleNamespace(db=db), rule):
                key = int(draw.draw_id)
                previous = by_id.get(key)
                if previous and (set(previous.payload["main"]) != set(draw.payload["main"])
                                 or previous.payload.get("special") != draw.payload.get("special")):
                    raise ValueError(f"Conflicting results for {rule.name} #{draw.draw_id}.")
                by_id[key] = draw
    ids = sorted(by_id)
    if not ids:
        raise ValueError(f"No stored draws for {rule.name}.")
    # A rolling window must contain consecutive draws even if an older database has gaps.
    start = ids[-1]
    while start - 1 in by_id:
        start -= 1
    draws = [by_id[index] for index in range(start, ids[-1] + 1)]
    times = [aware_time(draw.draw_at_utc) for draw in draws]
    if times != sorted(times):
        raise ValueError(f"Inconsistent draw dates for {rule.name}.")
    return draws


def uniform_rate(rule):
    selections = {"main": list(range(1, rule.selected + 1))}
    total = comb(rule.population, rule.selected)
    if rule.game_id == "lotto":
        total *= rule.special_max
        selections["special"] = 1
    ticket = Ticket(rule.game_id, rule.mode_id, rule.rule_version, selections, cost_vnd=rule.price_vnd)
    misses = int(total * probabilities(rule, ticket)["Không trúng"])
    return 1 - comb(misses, 4) / comb(total, 4)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("game", choices=(*GAMES, "all"))
    parser.add_argument("mode", choices=("backtest", "predict"))
    parser.add_argument("--db", action="append", type=Path, help="SQLite history path. Repeat to merge databases.")
    parser.add_argument("--groups", type=int, default=512, help="Groups of four per method per tested draw.")
    args = parser.parse_args()
    paths = args.db
    if paths is None:
        root = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share"))
        default_paths = [root / "Programs/LottoLens/data/history.sqlite3", root / "VietlottDesktop/history.sqlite3"]
        paths = [path for path in default_paths if path.is_file()]
    try:
        for game in GAMES if args.game == "all" else (args.game,):
            rule = get_rule(game)
            draws = load_draws(rule, paths)
            if args.mode == "predict":
                sample = draws[-WINDOW:]
                rng = Random(f"pair-v1/predict/{game}/{draws[-1].draw_id}")
                tickets = four_tickets(rule, fit(rule, sample), rng, use_pairs=True)
                latest_date = aware_time(sample[-1].draw_at_utc).astimezone(timezone(timedelta(hours=7))).date()
                print(f"{rule.name} | experimental | history #{sample[0].draw_id}–#{sample[-1].draw_id} ({latest_date} ICT)")
                for ticket in tickets:
                    print(" ".join(f"{number:02}" for number in ticket.selections["main"]),
                          f"+ {ticket.selections['special']:02}" if game == "lotto" else "")
                continue
            print(f"{rule.name} | {len(draws)} consecutive local draws | latest #{draws[-1].draw_id}", flush=True)
            rows = backtest(rule, draws, args.groups)
            print(f"Uniform: {uniform_rate(rule):.3%} | {args.groups} groups of four per method", flush=True)
            midpoint = len(rows) // 2
            for span in (rows, rows[:midpoint], rows[midpoint:]):
                if span:
                    bayes = mean(row[1] for row in span)
                    pairs = mean(row[2] for row in span)
                    print(f"{len(span)} draws #{span[0][0]}–#{span[-1][0]} | Bayes: {bayes:.3%} | pairs: {pairs:.3%}", flush=True)
    except (ValueError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
