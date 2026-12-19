"""Compare the best main-number match among four tickets for the same draw."""
from dataclasses import replace
from collections import defaultdict
from datetime import timedelta, timezone
from random import Random

from .domain import Ticket, aware_time, validate_ticket
from .ai_generation import AI_METHOD
from .ai_methods import OPTIMIZE, SIGNAL
from .generation import generate
from .sources import CancelledError

GAMES = {"mega", "power", "lotto"}
METHOD = "four_disjoint_v1"
BASELINES = 200


def diversify(rule, tickets, rng):
    if rule.game_id not in GAMES or len(tickets) != 4:
        raise ValueError("Cần đúng 4 bộ Mega, Power hoặc Lotto.")
    for ticket in tickets:
        validate_ticket(rule, ticket)
    all_numbers = set().union(*(t.selections["main"] for t in tickets))
    spare = sorted(set(range(1, rule.population + 1)) - all_numbers)
    rng.shuffle(spare)
    kept, output = set(), []
    for ticket in tickets:
        numbers = []
        for number in ticket.selections["main"]:
            numbers.append(spare.pop() if number in kept else number)
            kept.add(number)
        updated = replace(ticket, selections={**ticket.selections, "main": sorted(numbers)})
        validate_ticket(rule, updated)
        output.append(updated)
    return output


def best_match(tickets, result):
    return max(len(result.intersection(t.selections["main"])) for t in tickets)


def archived_four(rule, records, draw):
    # Official history can be date-only. A previous Vietnam calendar date is unambiguous.
    vietnam = timezone(timedelta(hours=7))
    day = aware_time(draw.draw_at_utc).astimezone(vietnam).date()
    prior = [r for r in records if aware_time(r["created_at_utc"]).astimezone(vietnam).date() < day]
    if len(prior) == 4 and len({r["method"] for r in prior}) == 1:
        tickets = [Ticket(**r["ticket"]) for r in prior]
        for ticket in tickets:
            validate_ticket(rule, ticket)
        if len({(tuple(sorted(t.selections["main"])), t.selections.get("special")) for t in tickets}) == 4:
            return tickets


def compare_four(rule, draws, window, cancel=lambda: False, progress=lambda *_: None, *, records=()):
    if rule.game_id not in GAMES or not 1 <= window < len(draws):
        raise ValueError("Cần đủ lịch sử trước kỳ đối chiếu cho Mega, Power hoặc Lotto.")
    ordered = sorted(draws, key=lambda d: (aware_time(d.draw_at_utc), int(d.draw_id) if d.draw_id.isdecimal() else 0, d.draw_id))
    population = range(1, rule.population + 1)
    archived = defaultdict(list)
    for record in records:
        target = record["target_draw_id"].strip()
        if record["method"] in (AI_METHOD, OPTIMIZE, SIGNAL) and target.isascii() and target.isdecimal():
            archived[int(target)].append(record)
    scores = []
    for i in range(window, len(ordered)):
        draw = ordered[i]
        seed = f"four-v1/{rule.game_id}/{draw.draw_id}/"
        original = generate(rule, ordered[i-window:i], 4, "bayes90_v1", Random(seed+"sets"), window)
        spread = diversify(rule, original, Random(seed+"spread"))
        actual = set(draw.payload["main"])
        rng = Random(seed+"random")
        counts = [0] * (rule.selected + 1)
        for j in range(BASELINES):
            if j % 32 == 0 and cancel():
                raise CancelledError("Đã hủy kiểm chứng.")
            group = set()
            while len(group) < 4:
                main = tuple(sorted(rng.sample(population, rule.selected)))
                special = rng.randint(1, rule.special_max) if rule.game_id == "lotto" else None
                group.add((main, special))
            counts[max(len(actual.intersection(main)) for main, _ in group)] += 1
        scores.append(dict(draw=draw.draw_id, original=best_match(original, actual),
                           spread=best_match(spread, actual), random_counts=counts))
        saved = archived_four(rule, archived[int(draw.draw_id)], draw) if draw.draw_id.isascii() and draw.draw_id.isdecimal() else None
        if saved:
            scores[-1]["saved_ai"] = best_match(saved, actual)
        progress(len(scores), len(ordered)-window)
    return dict(kind="best_four", status="completed", game=rule.name, window=window,
                groups_per_draw=BASELINES, scores=scores)
