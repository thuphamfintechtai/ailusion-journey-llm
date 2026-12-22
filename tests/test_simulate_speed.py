"""Bước chạy thử lịch: nhớ kết quả và cắt nhánh không được đổi lịch, và không chặn event loop."""

from __future__ import annotations

import asyncio
import random
import threading
from typing import Any

import pytest

from ailusion.itinerary.coordinator import simulate as S
from ailusion.itinerary.shared.models import STAY, DayPlan, DayWindow, Place

MEMOS = (S._RUNS, S._VISITS, S._MEALS, S._SPOTS)


def _world(rng: random.Random) -> tuple[dict[str, Place], dict[tuple[str, str], float]]:
    places: dict[str, Place] = {}
    kinds = ["Bãi biển", "Bảo tàng", "Chùa", "Chợ đêm", "Spa", "Công viên"]
    spans = [(420, 1290), (360, 840), (480, 1020), (600, 1320), (960, 1380), None]
    for i in range(6):
        places[f"v{i}"] = Place(f"v{i}", f"Chỗ {i}", kinds[i], "visit", 16.0, 108.0 + i / 100)
    for i in range(6):
        places[f"q{i}"] = Place(f"q{i}", f"Quán số {i}", "Nhà hàng", "meal", 16.0, 108.0 - i / 100)
    for p in places.values():
        p.hours[1] = rng.choice(spans[:5] if p.kind == "meal" else spans)
        p.stay_low, p.stay_high = (45, 75) if p.kind == "meal" else (60, 120)
        if rng.random() < 0.2:
            p.breaks[1] = [(690, 780)]
    places["v1"].must, places["v1"].must_time = rng.random() < 0.3, "15:00"
    points = [STAY, *places]
    matrix = {(a, b): float(rng.randint(3, 40)) for a in points for b in points if a != b}
    return places, matrix


def _window(rng: random.Random) -> DayWindow:
    blocked = rng.choice([[], ["13:30–15:30"], ["17:00–23:00"]])
    return DayWindow(
        day=1,
        day_start="08:00",
        day_end=rng.choice(["14:00", "22:00"]),
        free_minutes=840,
        blocked_slots=blocked,
        nap=rng.random() < 0.5,
    )


@pytest.mark.parametrize("seed", range(12))
def test_memo_gives_the_same_timeline_and_meals(seed: int) -> None:
    """Nhớ từng chặng ghé / cách đặt quán cho đúng kết quả như tính lại từ đầu."""
    rng = random.Random(seed)
    places, matrix = _world(rng)
    window = _window(rng)
    orders = [
        rng.sample([f"v{i}" for i in range(6)], 3) + rng.sample([f"q{i}" for i in range(6)], 2)
        for _ in range(12)
    ]
    for order in orders:
        rng.shuffle(order)
    spare = ["q4", "q5"]

    def run_all() -> list[Any]:
        out: list[Any] = []
        for order in orders:
            for long_stay in (False, True):
                plan = DayPlan(id="L", day=1, leave_stay="08:00", stops=list(order))
                out.append(S.simulate(plan, places, matrix, window, [], long_stay))
            plan = DayPlan(id="L", day=1, leave_stay="08:00", stops=list(order))
            out.append((S.place_meals(plan, places, matrix, window, spare), plan.stops))
        return out

    plain = run_all()
    tokens = [(var, var.set({})) for var in MEMOS]
    try:
        assert run_all() == plain
        assert run_all() == plain  # lượt 2 lấy toàn bản đã nhớ
        assert S._VISITS.get()
    finally:
        for var, token in tokens:
            var.reset(token)


async def test_each_keeps_the_event_loop_free_and_shares_the_memo() -> None:
    """Tính toán chạy ở luồng khác (health, tiến độ vẫn trả lời), vẫn thấy bộ nhớ của lượt này."""
    token = S._MEALS.set({})
    beats, done = 0, asyncio.Event()

    async def heartbeat() -> None:
        nonlocal beats
        while not done.is_set():
            beats += 1
            await asyncio.sleep(0.005)

    main, release = threading.get_ident(), threading.Event()

    def step(plan: DayPlan) -> int:
        assert threading.get_ident() != main
        S._MEALS.get()[plan.id] = ()  # type: ignore[index]
        release.wait(0.1)
        return 1

    try:
        task = asyncio.create_task(heartbeat())
        plans = [DayPlan(id=f"L{i}", day=1, leave_stay="08:00", stops=[]) for i in range(2)]
        assert await S._each(plans, step) == 2
        done.set()
        await task
        assert beats >= 5
        assert set(S._MEALS.get() or {}) == {"L0", "L1"}
    finally:
        S._MEALS.reset(token)
