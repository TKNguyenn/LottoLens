"""Offline regression check for the rolling-window pair experiment."""

from dataclasses import replace
from random import Random

from app.domain import validate_ticket
from app.rules import get_rule
from app.simulation import random_draw
from scripts.pair_prediction import GAMES, WINDOW, backtest, fit, four_tickets


def main():
    for game in GAMES:
        rule = get_rule(game)
        rng = Random(17)
        draws = []
        for index in range(1, WINDOW + 4):
            draw = random_draw(rule, rng, index)
            pair = [1, 2] if index % 2 else [3, 4]
            main = pair + rng.sample(range(5, rule.population), rule.drawn - 2)
            special = {"special": rule.population} if game == "power" else {}
            draws.append(replace(draw, payload={**draw.payload, "main": main, **special}))
        model = fit(rule, draws[:WINDOW])
        assert model.pair_factor[1][2] > 1 > model.pair_factor[1][3]
        tickets = four_tickets(rule, model, Random(19), use_pairs=True)
        assert tickets == four_tickets(rule, model, Random(19), use_pairs=True)
        assert len({tuple(t.selections["main"]) for t in tickets}) == 4
        for ticket in tickets:
            validate_ticket(rule, ticket)
        assert backtest(rule, draws, 4)[:-1] == backtest(rule, draws[:-1], 4)
        try:
            fit(rule, draws[:WINDOW - 1])
        except ValueError:
            pass
        else:
            raise AssertionError("Accepted a short training window")
    print("Pair learning, legal tickets, reproducibility and replay cutoff passed.")


if __name__ == "__main__":
    main()
