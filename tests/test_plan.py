"""A model's plan: a tree of portfolios decided alone and groups decided together, in series, each step given what the
accepted steps before it took, and in parallel. It is checked before anything decides, saved with the run, and printed
by `trellis plan`; chains run as one piece of work, and work a dead worker took is tried again alone, a chain one step
at a time. A group's own calls, `map_portfolios` and `decide_each`, run on the run's workers."""

import json
import logging
import os
import pickle
import re
import socket
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest
from builders import Clock, Rows, loader
from fi_core import logs
from fi_core.storage import Root
from toys import allocator, households, pipelined

import trellis
from trellis import engine, models, testing
from trellis.cli import main
from trellis.contract import Group, Tables, declared
from trellis.deciding import Unit, UnitDecided, decide_all
from trellis.errors import ContractError as RuntimeContractError
from trellis.errors import WorkerDiedError
from trellis.plan import Plan
from trellis.runs import Run, run_model
from trellis.snapshots import read_info
from trellis.testing import AS_OF, ContractError, check_pickles, frame

HOUSEHOLDS = models.load("toys.households")
LISTED = [
    {"portfolio_id": "P1", "household": "H1", "tier": 1, "sleeve": "S1", "cash": 30_000.0},
    {"portfolio_id": "P2", "household": "H1", "tier": 1, "sleeve": "S1", "cash": 30_000.0},
    {"portfolio_id": "P3", "household": None, "tier": 1, "sleeve": "S2", "cash": 20_000.0},
    {"portfolio_id": "P4", "household": "H2", "tier": 2, "sleeve": "S1", "cash": 40_000.0},
    {"portfolio_id": "P5", "household": "H2", "tier": 2, "sleeve": "S1", "cash": 20_000.0},
    {"portfolio_id": "P6", "household": None, "tier": 2, "sleeve": "S2", "cash": 50_000.0},
]
"""Two households and two portfolios of none, over two tiers and two sleeves, with 190,000 of cash for 100,000 of supply."""
HOUSEHOLD_SOURCE = Rows({households.PORTFOLIOS: frame(households.PORTFOLIOS, *LISTED)})

ALLOCATOR = models.load("toys.allocator")
ALLOCATOR_SOURCE = Rows(
    {
        allocator.PORTFOLIOS: frame(
            allocator.PORTFOLIOS,
            {"portfolio_id": "P1", "sleeve": "S1", "cash": 10_000.0},
            {"portfolio_id": "P2", "sleeve": "S1", "cash": 30_000.0},
            {"portfolio_id": "P3", "sleeve": "S2", "cash": 60_000.0},
        )
    }
)


def params(tmp_path: Path, **values: object) -> Path:
    (path := tmp_path / f"params-{len(list(tmp_path.glob('params-*')))}.json").write_text(json.dumps(values))
    return path


def run_households(tmp_path: Path, *, workers: int = 1, **values: object) -> Run:
    root = Root.at(tmp_path / "snapshots")
    return run_model(loader(HOUSEHOLD_SOURCE), root, HOUSEHOLDS, params(tmp_path, **values), as_of_date=AS_OF, workers=workers, clock=Clock())


def run_allocator(tmp_path: Path, *, workers: int = 1, **values: object) -> Run:
    root = Root.at(tmp_path / "snapshots")
    return run_model(loader(ALLOCATOR_SOURCE), root, ALLOCATOR, params(tmp_path, **values), as_of_date=AS_OF, workers=workers, clock=Clock())


def bought(ran: Run) -> dict[str, float]:
    buys = ran.tables.buys
    return {o.portfolio_id: float(buys.loc[buys["portfolio_id"] == o.portfolio_id, "quantity"].sum()) for o in ran.outcomes}


def reasons(ran: Run) -> dict[str, list[str]]:
    return {o.portfolio_id: o.reasons for o in ran.outcomes if not o.accepted}


# a plan, as a value


def test_a_plan_drops_empty_steps_flattens_steps_of_its_own_kind_and_unwraps_a_lone_step() -> None:
    assert Plan.series([Plan.series(["P1", "P2"]), Plan.parallel([]), "P3"]) == Plan.series(["P1", "P2", "P3"])
    assert Plan.parallel([Plan.series(["P1"])]) == Plan("portfolio", "P1")
    assert Plan.parallel([Plan.parallel(["P1"]), Plan.group("G", ["P2"])]).steps == (Plan("portfolio", "P1"), Plan.group("G", ["P2"]))
    assert Plan.series([]).empty


def test_a_plan_refuses_a_bare_id_where_it_takes_a_list_and_a_group_of_no_portfolios() -> None:
    with pytest.raises(TypeError, match=r"Plan.series takes a list of steps.*write Plan.series\(\['P1'\]\)"):
        Plan.series("P1")
    with pytest.raises(TypeError, match="takes a list of portfolio ids, not str"):
        Plan.group("G", "P1")
    with pytest.raises(ValueError, match=r"Plan.group\('G', ...\) has no portfolios"):
        Plan.group("G", [])
    with pytest.raises(TypeError, match="a step is a portfolio id or a Plan, not int 1"):
        Plan.parallel([1])  # ty: ignore[no-matching-overload] -- the mistake


def test_waves_groups_and_chains_build_the_shapes_they_name() -> None:
    waves = Plan.waves([{"H1": ["P1", "P2"]}, ["P3", "P4"], Plan.group("H2", ["P5"])])
    chains = Plan.chains({"S1": ["P1", "P2"], "S2": ["P3"]})

    assert waves == Plan.series([Plan.group("H1", ["P1", "P2"]), Plan.parallel(["P3", "P4"]), Plan.group("H2", ["P5"])])
    assert Plan.groups({"H1": ["P1"]}, solo=["P2"]) == Plan.parallel([Plan.group("H1", ["P1"]), "P2"])
    assert chains == Plan.parallel([Plan.series(["P1", "P2"]), "P3"])
    assert chains.portfolios() == ["P1", "P2", "P3"]
    assert [leaf.id for leaf in chains.after_something()] == ["P2"]
    assert not chains.has_groups
    assert waves.has_groups


def test_a_plan_saves_as_json_and_reads_back_the_same() -> None:
    plan = Plan.waves([{"H1": ["P1", "P2"]}, Plan.chains([["P3", "P4"], ["P5"]])])

    saved = plan.to_json()

    assert saved == {"series": [{"group": "H1", "portfolios": ["P1", "P2"]}, {"parallel": [{"series": ["P3", "P4"]}, "P5"]}]}
    assert Plan.from_json(json.loads(json.dumps(saved))) == plan
    with pytest.raises(ValueError, match="not a saved plan"):
        Plan.from_json({"sequence": []})


def test_a_plans_summary_shows_its_shape_and_cuts_long_lists_short() -> None:
    plan = Plan.series([Plan.group("H1", [f"P{i}" for i in range(20)]), Plan.parallel(["Q1", "Q2"])])

    assert plan.summary().splitlines() == ["series:", "  group H1: P0, P1, P2, P3, P4, P5, P6, P7, ... (20 in all)", "  parallel: Q1, Q2"]


# households, decided alone and together, in waves and chains


@pytest.mark.parametrize("workers", [1, 2], ids=["in-process", "in-workers"])
@pytest.mark.parametrize(
    ("shape", "expected"),
    [
        ("mixed", {"P1": 30_000.0, "P2": 30_000.0, "P3": 20_000.0, "P4": 40_000.0, "P5": 20_000.0, "P6": 50_000.0}),  # at once: each sees all the supply
        ("waves", {"P1": 30_000.0, "P2": 30_000.0, "P3": 20_000.0, "P4": 13_000.0, "P5": 6_000.0, "P6": 20_000.0}),  # tier 2 shares the 20,000 tier 1 left
        ("chains", {"P1": 30_000.0, "P2": 30_000.0, "P3": 20_000.0, "P4": 40_000.0, "P5": 0.0, "P6": 50_000.0}),  # each sleeve in turn, the sleeves at once
        ("series", {"P1": 30_000.0, "P2": 30_000.0, "P3": 1_000.0, "P4": 26_000.0, "P5": 13_000.0, "P6": 0.0}),  # H1, H2, then P3 and P6
    ],
)
def test_households_and_lone_portfolios_decide_as_the_plan_says_each_step_given_what_those_before_it_took(tmp_path: Path, workers: int, shape: str, expected: dict[str, float]) -> None:
    ran = run_households(tmp_path, workers=workers, shape=shape)

    assert ran.ok
    assert bought(ran) == expected
    assert read_info(Root.at(tmp_path / "snapshots") / str(ran.run_id)).plan == ran.plan


def test_a_mixed_plan_saves_its_groups_and_the_portfolios_decided_alone_in_none(tmp_path: Path) -> None:
    ran = run_households(tmp_path, shape="waves")

    assert ran.plan == Plan.series([Plan.parallel([Plan.group("H1", ["P1", "P2"]), "P3"]), Plan.parallel([Plan.group("H2", ["P4", "P5"]), "P6"])])
    assert ran.group_members.to_numpy().tolist() == [["H1", "P1"], ["H1", "P2"], ["H2", "P4"], ["H2", "P5"]]
    assert (Root.at(tmp_path / "snapshots") / str(ran.run_id) / "groups.parquet").exists()
    assert ran.summary().splitlines()[1:4] == ["plan:", "  series:", "    parallel:"]


def test_a_rejected_step_gives_nothing_to_the_steps_after_it(tmp_path: Path) -> None:
    ran = run_households(tmp_path, shape="waves", refuse=["H1"], unready=["P3"])

    assert reasons(ran) == {"P1": ["household H1 is held back"], "P2": ["household H1 is held back"], "P3": ["no cash to invest"]}
    assert bought(ran) == {"P1": 0.0, "P2": 0.0, "P3": 0.0, "P4": 40_000.0, "P5": 20_000.0, "P6": 50_000.0}  # tier 2 has the whole supply
    assert ran.plan is not None
    assert "P3" in ran.plan.portfolios()  # planned before prepare_portfolio rejected it


def test_a_reject_from_decide_rejects_its_portfolio_with_its_reason_and_logs_no_traceback(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="trellis"):
        ran = run_households(tmp_path, refuse=["P6"])

    assert reasons(ran) == {"P6": ["P6 is held back"]}
    assert not [record for record in caplog.records if bool(record.exc_info)]


def test_a_chain_whose_worker_dies_is_tried_again_a_step_at_a_time_each_alone(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    ran = run_households(tmp_path, workers=2, shape="chains", die=["P2"], die_once=str(tmp_path / "died"))

    assert (tmp_path / "died").exists()
    assert bought(ran) == {"P1": 30_000.0, "P2": 30_000.0, "P3": 20_000.0, "P4": 40_000.0, "P5": 0.0, "P6": 50_000.0}  # as it would have
    assert any("a worker process died" in record.getMessage() for record in caplog.records)


def test_a_step_whose_worker_dies_again_alone_fails_the_run_naming_it_and_its_data_is_saved(tmp_path: Path) -> None:
    with pytest.raises(WorkerDiedError, match=r"^portfolio P2 killed its worker process twice, the second time alone"):
        run_households(tmp_path, workers=2, shape="chains", die=["P2"])

    [folder] = (tmp_path / "snapshots").iterdir()
    assert read_info(Root.at(folder)).state == "loaded"  # its data saved: it replays


def test_a_household_whose_worker_dies_again_alone_fails_the_run_naming_it(tmp_path: Path) -> None:
    with pytest.raises(WorkerDiedError, match=r"^group H2 killed its worker process twice"):
        run_households(tmp_path, workers=2, die=["H2"])


def test_the_plan_command_prints_the_plan_and_the_portfolios_not_ready_deciding_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    (data := tmp_path / "data").mkdir()
    frame(households.PORTFOLIOS, *LISTED).to_csv(data / "portfolios.csv", index=False)
    monkeypatch.setenv("TRELLIS_SNAPSHOT_ROOT", str(tmp_path / "snapshots"))

    assert main(["plan", "toys.households", "--params", str(params(tmp_path, shape="waves")), "--as-of", "2026-10-16", "--data", str(data), "--portfolios", "P1", "P2", "P4", "P5", "P6", "P9"]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "plan:",
        "  series:",
        "    group H1: P1, P2",
        "    parallel:",
        "      group H2: P4, P5",
        "      P6",
        "P9: not ready: not one of the portfolios the model lists on 2026-10-16",
    ]
    assert not (tmp_path / "snapshots").exists()


# a group's own calls on the run's workers: map_portfolios and decide_each


@pytest.mark.parametrize("workers", [1, 2], ids=["in-process", "in-workers"])
@pytest.mark.parametrize("by_sleeve", [False, True], ids=["one-group", "a-group-per-sleeve"])
def test_a_group_asks_each_portfolio_then_decides_each_alone(tmp_path: Path, workers: int, by_sleeve: bool) -> None:  # noqa: FBT001
    ran = run_allocator(tmp_path, workers=workers, by_sleeve=by_sleeve)

    assert ran.ok
    assert bought(ran) == ({"P1": 25_000.0, "P2": 75_000.0, "P3": 100_000.0} if by_sleeve else {"P1": 10_000.0, "P2": 30_000.0, "P3": 60_000.0})
    assert ran.group_metrics["value"].tolist() == ([40_000.0, 60_000.0] if by_sleeve else [100_000.0])


@pytest.mark.parametrize("workers", [1, 2], ids=["in-process", "in-workers"])
def test_one_portfolio_that_fails_or_rejects_in_decide_each_is_rejected_alone(tmp_path: Path, workers: int) -> None:
    ran = run_allocator(tmp_path, workers=workers, fail=["P2"], refuse=["P3"])

    found = reasons(ran)
    assert re.fullmatch(r"RuntimeError: the solver crashed on P2, at tests/toys/allocator\.py:\d+ in solve", found["P2"][0])
    assert found["P3"] == ["P3 is held back"]
    assert bought(ran)["P1"] == 10_000.0
    assert ran.group_outcomes[0].reasons == []


def test_decide_each_refuses_a_function_a_worker_cannot_import_even_with_no_workers(tmp_path: Path) -> None:
    ran = run_allocator(tmp_path, closure=True)

    assert {reason[0].split(", at ")[0] for reason in reasons(ran).values()} == {
        "TypeError: group.decide_each takes a function defined at the top level of a module, so worker processes can import it, not 'decide_group.<locals>.inner': define it beside decide_group"
    }


def test_a_group_whose_decide_each_loses_a_worker_is_decided_again_alone(tmp_path: Path) -> None:
    ran = run_allocator(tmp_path, workers=2, die=["P2"], die_once=str(tmp_path / "died"))

    assert (tmp_path / "died").exists()
    assert bought(ran) == {"P1": 10_000.0, "P2": 30_000.0, "P3": 60_000.0}


def test_a_group_whose_decide_each_kills_its_worker_alone_fails_the_run(tmp_path: Path) -> None:
    with pytest.raises(WorkerDiedError, match=r"^group all killed its worker process twice"):
        run_allocator(tmp_path, workers=2, die=["P2"])


# the contract's pieces


def test_a_test_group_slices_its_data_on_first_read_and_runs_its_calls_here() -> None:
    sliced = testing.data(allocator.Data, portfolios=ALLOCATOR_SOURCE.frames[str(allocator.PORTFOLIOS.query)], portfolio_ids=["P1", "P2", "P3"])
    group = testing.group(data=sliced, params=allocator.Params())

    decisions = allocator.decide_group(group, sliced, allocator.Params())

    assert list(group.portfolio_ids) == ["P1", "P2", "P3"]
    assert group.portfolios["P2"].portfolios["cash"].tolist() == [30_000.0]
    assert decisions.kind == "each"
    assert decisions.portfolios is not None
    assert decisions.portfolios["P3"].buys["quantity"].tolist() == [60_000.0]  # ty: ignore[missing-attribute] -- the toy's Results
    assert decisions.metrics == {"asked": 100_000.0}


def scaled(portfolio: float, shared: object, params: object, factor: float) -> float:  # noqa: ARG001
    """Work for a group of numbers: each portfolio scaled."""
    return portfolio * factor


def solved(portfolio: float, shared: object, params: object, factor: float) -> trellis.Results:  # noqa: ARG001
    """A decision for a group of numbers."""
    return trellis.Results()


def test_a_group_refuses_state_and_each_together_and_each_that_misses_a_portfolio() -> None:
    group: Group[trellis.Datasets, float] = testing.group(portfolios={"P1": 1.0, "P2": 2.0})

    assert group.map_portfolios(scaled, state=2.0) == {"P1": 2.0, "P2": 4.0}  # its portfolios, as given
    assert group.map_portfolios(scaled, each={"P1": 3.0, "P2": 1.0}) == {"P1": 3.0, "P2": 2.0}
    with pytest.raises(TypeError, match="give state, for every portfolio, or each, by portfolio id, not both"):
        group.map_portfolios(scaled, state=1.0, each={"P1": 1.0, "P2": 1.0})  # ty: ignore[no-matching-overload] -- testing runtime rejection
    with pytest.raises(ValueError, match=r"each has no value for portfolios \['P2'\] of group all"):
        group.decide_each(solved, each={"P1": 1.0})
    with pytest.raises(TypeError, match="made without data"):
        _ = group.data


def test_tables_take_a_table_as_well_as_its_name_and_give_an_empty_frame_for_one_not_decided() -> None:
    earlier = Tables({})

    found = earlier[households.Results.buys]

    assert found.empty
    assert list(found.columns) == ["portfolio_id", "item_id", "quantity"]
    with pytest.raises(KeyError, match="no result table 'buys'"):
        earlier["buys"]


def test_a_reject_pickles_with_its_reasons() -> None:
    rejected = pickle.loads(pickle.dumps(trellis.Reject(["a", "b"])))  # noqa: S301 -- made here

    assert rejected.reasons == ("a", "b")
    assert trellis.Reject("one").reasons == ("one",)


def test_log_fields_of_a_block_belong_to_its_thread_alone() -> None:
    with logs.fields(portfolio_id="P1"):
        assert logs.bound()["portfolio_id"] == "P1"
    assert "portfolio_id" not in logs.bound()


def test_the_contract_tests_refuse_a_prepared_portfolio_that_does_not_pickle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (fixture := tmp_path / "fixture").mkdir()
    frame(households.PORTFOLIOS, *LISTED).to_csv(fixture / "portfolios.csv", index=False)
    (fixture / "fixture.json").write_text('{"as_of_date": "2026-10-16"}')
    (tmp_path / "params.json").write_text("{}")
    check_pickles(HOUSEHOLDS, fixture, tmp_path / "params.json")
    monkeypatch.setattr(households, "Portfolio", lambda *_: lambda: None)
    unpicklable = models.load("toys.households")

    with pytest.raises(ContractError, match="prepare_portfolio for P1 returns what does not pickle"):
        check_pickles(unpicklable, fixture, tmp_path / "params.json")


def test_a_plan_from_python_shows_on_the_runs_summary(tmp_path: Path) -> None:
    ran = run_households(tmp_path, shape="chains")

    assert ran.summary().splitlines()[1:4] == ["plan:", "  parallel:", "    series: P1, P2, P4, P5"]
    assert isinstance(ran.tables.buys, pd.DataFrame)


# pre-prepare plan & pipelining


def _run_pipelined(tmp_path: Path, rows: list[dict[str, object]], *, workers: int = 2, **values: object) -> Run:
    tmp_path.mkdir(parents=True, exist_ok=True)
    source = Rows({pipelined.PORTFOLIOS: frame(pipelined.PORTFOLIOS, *rows)})
    return run_model(loader(source), Root.at(tmp_path / "snapshots"), models.load("toys.pipelined"), params(tmp_path, **values), as_of_date=AS_OF, workers=workers, clock=Clock())


def test_a_series_starts_deciding_before_later_portfolios_finish_preparing(tmp_path: Path) -> None:
    events = tmp_path / "events"
    events.mkdir()
    rows: list[dict[str, object]] = [{"portfolio_id": f"P{i}", "group_id": "G1"} for i in range(1, 7)]

    ran = _run_pipelined(tmp_path, rows, workers=2, shape="series", prep_sleep_s=0.15, decide_sleep_s=0.05, events_dir=str(events))

    assert ran.ok
    decide_p1 = float((events / "decide-start-P1.txt").read_text(encoding="utf-8"))
    prep_end_p6 = float((events / "prep-end-P6.txt").read_text(encoding="utf-8"))
    assert decide_p1 < prep_end_p6  # P1 started deciding while later portfolios were still preparing
    assert ran.tables.out.set_index("portfolio_id")["value"].to_dict() == {"P1": 1.0, "P2": 2.0, "P3": 4.0, "P4": 8.0, "P5": 16.0, "P6": 32.0}


def test_mid_series_prepare_failures_reject_only_those_portfolios_and_pass_nothing_to_earlier(tmp_path: Path) -> None:
    rows: list[dict[str, object]] = [{"portfolio_id": f"P{i}", "group_id": "G1"} for i in range(1, 5)]

    ran = _run_pipelined(tmp_path, rows, workers=2, shape="series", fail_prep=["P2"], reject_prep=["P3"])

    found = reasons(ran)
    assert set(found) == {"P2", "P3"}
    assert found["P2"][0].startswith("RuntimeError: prepare failed on P2, at tests/toys/pipelined.py:")
    assert found["P3"] == ["P3 rejected in prepare"]
    assert ran.tables.out.set_index("portfolio_id")["value"].to_dict() == {"P1": 1.0, "P4": 2.0}


@pytest.mark.parametrize("workers", [1, 2], ids=["in-process", "in-workers"])
def test_groups_exclude_prepare_failures_and_skip_groups_with_no_ready_members(tmp_path: Path, workers: int) -> None:
    rows: list[dict[str, object]] = [{"portfolio_id": "P1", "group_id": "G1"}, {"portfolio_id": "P2", "group_id": "G1"}, {"portfolio_id": "P3", "group_id": "G2"}]

    ran = _run_pipelined(tmp_path, rows, workers=workers, shape="groups", fail_prep=["P2"], reject_prep=["P3"])

    assert set(reasons(ran)) == {"P2", "P3"}
    assert ran.tables.out.set_index("portfolio_id")["value"].to_dict() == {"P1": 1.0}  # G1 ran with only P1
    assert [g.group_id for g in ran.group_outcomes] == ["G1"]  # G2 had no ready members, so decide_group was skipped
    assert ran.group_outcomes[0].portfolio_ids == ["P1"]


def test_a_worker_death_during_pipelined_prepare_recovers_if_transient_and_fails_if_fatal(tmp_path: Path) -> None:
    rows: list[dict[str, object]] = [{"portfolio_id": f"P{i}", "group_id": "G1"} for i in range(1, 5)]

    recovered = _run_pipelined(tmp_path / "ok", rows, workers=2, shape="series", die_prep=["P2"], die_prep_once=str(tmp_path / "died"))

    assert (tmp_path / "died").exists()
    assert recovered.ok
    assert recovered.tables.out.set_index("portfolio_id")["value"].to_dict() == {"P1": 1.0, "P2": 2.0, "P3": 4.0, "P4": 8.0}

    with pytest.raises(WorkerDiedError, match=r"^portfolio P2 killed its worker process twice, the second time alone"):
        _run_pipelined(tmp_path / "fatal", rows, workers=2, shape="series", die_prep=["P2"])


def test_a_single_group_with_prepare_portfolio_and_decide_each_completes_without_starvation(tmp_path: Path) -> None:
    rows: list[dict[str, object]] = [{"portfolio_id": f"P{i}", "group_id": "G1"} for i in range(1, 7)]

    ran = _run_pipelined(tmp_path, rows, workers=2, shape="group_decide_each", reject_prep=["P4"])

    assert reasons(ran) == {"P4": ["P4 rejected in prepare"]}
    assert ran.tables.out.set_index("portfolio_id")["value"].to_dict() == {f"P{i}": 5.0 for i in (1, 2, 3, 5, 6)}


def test_a_series_without_prepare_portfolio_spawns_no_worker_pool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started = 0
    original = engine.Workers._start  # noqa: SLF001 -- verifying no pool is started

    def spy(self: engine.Workers[object, object, object], size: int) -> object:
        nonlocal started
        started += 1
        return original(self, size)

    def decide_one(_data: object, _shared: object, _params: object, *, earlier: object) -> trellis.Results:  # noqa: ARG001
        return pipelined.Results(out=pd.DataFrame({"item_id": ["X"], "value": [1.0]}))

    monkeypatch.setattr(engine.Workers, "_start", spy)
    model = models.read("toys.pipelined_noprep", pipelined)
    no_prep = replace(model, prepare_portfolio=None, decide=decide_one)
    rows: list[dict[str, object]] = [{"portfolio_id": "P1", "group_id": "G1"}, {"portfolio_id": "P2", "group_id": "G1"}]
    source = Rows({pipelined.PORTFOLIOS: frame(pipelined.PORTFOLIOS, *rows)})

    ran = run_model(loader(source), Root.at(tmp_path / "snapshots"), no_prep, params(tmp_path, shape="series"), as_of_date=AS_OF, workers=4, clock=Clock())

    assert ran.ok
    assert started == 0


def test_unit_decided_strips_prepared_payloads_so_workers_do_not_return_or_retain_them() -> None:
    hydrated = Unit("portfolio", "P1", ("P1",), prepared={"P1": object()}, prep_seconds={"P1": 0.1}, prep_errors={"P1": "err"})
    decided = UnitDecided(hydrated, [])

    assert decided.unit == Unit("portfolio", "P1", ("P1",))
    assert decided.unit.prepared is None
    assert decided.unit.prep_seconds == {}
    assert decided.unit.prep_errors == {}


def _temp_model(tmp_path: Path, on_path: list[str], monkeypatch: pytest.MonkeyPatch, name: str, source: str) -> models.LoadedModel:
    (tmp_path / f"{name}.py").write_text(source, encoding="utf-8")
    on_path.insert(0, str(tmp_path))
    existing = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", f"{tmp_path}{os.pathsep}{existing}" if existing else str(tmp_path))
    return models.load(name)


def test_plan_builders_reject_mapping_and_bytes_allow_mixed_waves_and_validate_json() -> None:
    with pytest.raises(TypeError, match=r"use Plan\.groups"):
        Plan.parallel({"S1": ["P1"]})
    with pytest.raises(TypeError, match=r"use Plan\.groups"):
        Plan.series({"S1": ["P1"]})
    with pytest.raises(TypeError, match=r"use Plan\.groups"):
        Plan.group("G", {"P1": 1})
    with pytest.raises(TypeError, match="not bytes"):
        Plan.series(b"P1")  # ty: ignore[no-matching-overload] -- testing runtime rejection

    mixed = Plan.waves([[Plan.group("G1", ["P1"]), "P2"], ["P3"]])
    assert mixed == Plan.series([Plan.parallel([Plan.group("G1", ["P1"]), "P2"]), "P3"])

    assert Plan.series([]).summary() == "series: (empty)"
    assert Plan.from_json(Plan("series", steps=(Plan("portfolio", "P1"),))) == Plan("portfolio", "P1")
    for bad in (
        "",
        {"group": "G1", "portfolios": ["P1"], "extra": 1},
        {"series": ["P1"], "parallel": ["P2"]},
        {"group": 123, "portfolios": ["P1"]},
        {"group": "G1", "portfolios": [None]},
        {"group": "G1", "portfolios": [""]},
    ):
        with pytest.raises(ValueError, match="not a saved plan"):
            Plan.from_json(bad)
    with pytest.raises(ValueError, match="non-empty str"):
        Plan("portfolio", "")
    with pytest.raises(ValueError, match="must not set id or portfolio_ids"):
        Plan("series", id="S1")


def test_series_of_groups_pauses_speculative_prefetch_past_group_boundary(tmp_path: Path, on_path: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    events = tmp_path / "events"
    events.mkdir()
    source = """
import time
from pathlib import Path
import pandas as pd
import trellis

class Row(trellis.Row):
    portfolio_id: trellis.Id
    grp: trellis.Id

class Out(trellis.Row):
    item_id: trellis.Id
    value: float

class Params(trellis.Params):
    events_dir: str

class Data(trellis.Datasets):
    portfolios = trellis.Dataset("portfolios", Row, source="file", query="p.csv", key=("portfolio_id",))

class Results(trellis.Results):
    out = trellis.Table(Out, key=("item_id",))

def prepare_portfolio(data: Data, shared: Data, params: Params) -> str:
    pid = str(data.portfolio_id)
    (Path(params.events_dir) / f"prep-{pid}.txt").write_text(f"{time.monotonic():.6f}", encoding="utf-8")
    return pid

def plan(data: Data, shared: Data, params: Params) -> trellis.Plan:
    return trellis.Plan.series([trellis.Plan.group("G1", ["P1", "P2", "P3"]), trellis.Plan.group("G2", ["P4", "P5", "P6"])])

def solve_one(portfolio: str, shared: Data, params: Params, prior: float) -> Results:
    (Path(params.events_dir) / f"solve-{portfolio}.txt").write_text(f"{time.monotonic():.6f}", encoding="utf-8")
    return Results(out=pd.DataFrame({"item_id": ["X"], "value": [prior + 1.0]}))

def decide_group(group: trellis.Group[Data, str], shared: Data, params: Params) -> trellis.Decisions:
    prior = float(group.earlier[Results.out]["value"].sum())
    return group.decide_each(solve_one, state=prior)
"""
    loaded = _temp_model(tmp_path, on_path, monkeypatch, "toy_series_groups", source)
    rows = [{"portfolio_id": f"P{i}", "grp": "G1" if i <= 3 else "G2"} for i in range(1, 7)]
    data = testing.data(loaded.data, portfolios=frame(declared(loaded.data)["portfolios"], *rows), portfolio_ids=[f"P{i}" for i in range(1, 7)])

    decided = decide_all(loaded, loaded.params.model_validate({"events_dir": str(events)}), data, [f"P{i}" for i in range(1, 7)], workers=2)

    assert all(o.accepted for o in decided.outcomes)
    assert [g.group_id for g in decided.group_outcomes] == ["G1", "G2"]
    g1_solve = max(float((events / f"solve-P{i}.txt").read_text()) for i in (1, 2, 3))
    g2_prep = min(float((events / f"prep-P{i}.txt").read_text()) for i in (4, 5, 6))
    assert g1_solve <= g2_prep  # G2 did not speculatively prefetch while G1 was waiting/running
    g2_val = [o.results.tables["out"]["value"].iloc[0] for o in decided.outcomes if o.portfolio_id == "P4" and o.results is not None]
    assert g2_val == [4.0]


def test_parallel_branch_group_is_not_starved_by_long_wave_lookahead(tmp_path: Path, on_path: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    events = tmp_path / "events"
    events.mkdir()
    source = """
import time
from pathlib import Path
import pandas as pd
import trellis

class Row(trellis.Row):
    portfolio_id: trellis.Id

class Out(trellis.Row):
    item_id: trellis.Id
    value: float

class Params(trellis.Params):
    events_dir: str

class Data(trellis.Datasets):
    portfolios = trellis.Dataset("portfolios", Row, source="file", query="p.csv", key=("portfolio_id",))

class Results(trellis.Results):
    out = trellis.Table(Out, key=("item_id",))

def prepare_portfolio(data: Data, shared: Data, params: Params) -> str:
    pid = str(data.portfolio_id)
    (Path(params.events_dir) / f"prep-{pid}.txt").write_text(f"{time.monotonic():.6f}", encoding="utf-8")
    return pid

def plan(data: Data, shared: Data, params: Params) -> trellis.Plan:
    wave2 = [f"B{i}" for i in range(36)]
    return trellis.Plan.parallel([trellis.Plan.waves([["A1"], wave2]), trellis.Plan.group("G1", ["Q1", "Q2"])])

def decide(portfolio: str, shared: Data, params: Params, *, earlier: trellis.Tables) -> Results:
    return Results(out=pd.DataFrame({"item_id": ["X"], "value": [1.0]}))

def decide_group(group: trellis.Group[Data, str], shared: Data, params: Params) -> trellis.Decisions:
    return trellis.Decisions({pid: Results(out=pd.DataFrame({"item_id": ["X"], "value": [2.0]})) for pid in group.portfolio_ids})
"""
    loaded = _temp_model(tmp_path, on_path, monkeypatch, "toy_parallel_starve", source)
    pids = ["A1", *[f"B{i}" for i in range(36)], "Q1", "Q2"]
    data = testing.data(loaded.data, portfolios=frame(declared(loaded.data)["portfolios"], *({"portfolio_id": pid} for pid in pids)), portfolio_ids=pids)

    decided = decide_all(loaded, loaded.params.model_validate({"events_dir": str(events)}), data, pids, workers=2)

    assert all(o.accepted for o in decided.outcomes)
    q1_prep = float((events / "prep-Q1.txt").read_text())
    b35_prep = float((events / "prep-B35.txt").read_text())
    assert q1_prep < b35_prep  # waiting group member Q1 prioritized ahead of speculative lookahead B35


@pytest.mark.parametrize("workers", [1, 2], ids=["in-process", "in-workers"])
def test_portfolio_id_with_group_prefix_does_not_collide_with_group(tmp_path: Path, on_path: list[str], monkeypatch: pytest.MonkeyPatch, workers: int) -> None:
    source = """
import pandas as pd
import trellis

class Row(trellis.Row):
    portfolio_id: trellis.Id

class Out(trellis.Row):
    item_id: trellis.Id
    value: float

class Data(trellis.Datasets):
    portfolios = trellis.Dataset("portfolios", Row, source="file", query="p.csv", key=("portfolio_id",))

class Results(trellis.Results):
    out = trellis.Table(Out, key=("item_id",))

def plan(data: Data, shared: Data, params: trellis.Params) -> trellis.Plan:
    return trellis.Plan.parallel([trellis.Plan.group("S1", ["P1"]), "group:S1"])

def decide(portfolio: Data, shared: Data, params: trellis.Params) -> Results:
    return Results(out=pd.DataFrame({"item_id": ["SOLO"], "value": [10.0]}))

def decide_group(group: trellis.Group[Data], shared: Data, params: trellis.Params) -> trellis.Decisions:
    return trellis.Decisions({pid: Results(out=pd.DataFrame({"item_id": ["GRP"], "value": [20.0]})) for pid in group.portfolio_ids})
"""
    loaded = _temp_model(tmp_path, on_path, monkeypatch, f"toy_key_collision_{workers}", source)
    pids = ["P1", "group:S1"]
    data = testing.data(loaded.data, portfolios=frame(declared(loaded.data)["portfolios"], *({"portfolio_id": pid} for pid in pids)), portfolio_ids=pids)

    decided = decide_all(loaded, trellis.Params(), data, pids, workers=workers)

    assert all(o.accepted for o in decided.outcomes)
    items = {o.portfolio_id: o.results.tables["out"]["item_id"].tolist() for o in decided.outcomes if o.results is not None}
    assert items == {"P1": ["GRP"], "group:S1": ["SOLO"]}


@pytest.mark.parametrize("workers", [1, 2], ids=["in-process", "in-workers"])
def test_prepare_portfolio_returning_none_is_preserved_in_pool_runner(tmp_path: Path, on_path: list[str], monkeypatch: pytest.MonkeyPatch, workers: int) -> None:
    source = """
import pandas as pd
import trellis

class Row(trellis.Row):
    portfolio_id: trellis.Id

class Out(trellis.Row):
    item_id: trellis.Id
    value: float

class Data(trellis.Datasets):
    portfolios = trellis.Dataset("portfolios", Row, source="file", query="p.csv", key=("portfolio_id",))

class Results(trellis.Results):
    out = trellis.Table(Out, key=("item_id",))

def prepare_portfolio(data: Data, shared: Data, params: trellis.Params) -> None:
    return None

def check_none(portfolio: object, shared: Data, params: trellis.Params, arg: object) -> bool:
    return portfolio is None

def decide_none(portfolio: object, shared: Data, params: trellis.Params, arg: object) -> Results:
    if portfolio is not None:
        msg = f"expected None, got {type(portfolio).__name__}"
        raise AssertionError(msg)
    return Results(out=pd.DataFrame({"item_id": ["OK"], "value": [1.0]}))

def decide_group(group: trellis.Group[Data, None], shared: Data, params: trellis.Params) -> trellis.Decisions:
    saw_none = group.map_portfolios(check_none)
    assert all(saw_none.values())
    return group.decide_each(decide_none)
"""
    loaded = _temp_model(tmp_path, on_path, monkeypatch, f"toy_none_prep_{workers}", source)
    pids = ["P1", "P2"]
    data = testing.data(loaded.data, portfolios=frame(declared(loaded.data)["portfolios"], *({"portfolio_id": pid} for pid in pids)), portfolio_ids=pids)

    decided = decide_all(loaded, trellis.Params(), data, pids, workers=workers)

    assert all(o.accepted for o in decided.outcomes)


def test_pool_runner_cancels_on_map_error_and_isolates_unpicklable_decide_each_return(tmp_path: Path, on_path: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    source = """
import time
import pandas as pd
import trellis

class Row(trellis.Row):
    portfolio_id: trellis.Id

class Out(trellis.Row):
    item_id: trellis.Id
    value: float

class Params(trellis.Params):
    mode: str

class Data(trellis.Datasets):
    portfolios = trellis.Dataset("portfolios", Row, source="file", query="p.csv", key=("portfolio_id",))

class Results(trellis.Results):
    out = trellis.Table(Out, key=("item_id",))

def map_fn(portfolio: Data, shared: Data, params: Params, arg: object) -> float:
    if portfolio.portfolio_id == "P1":
        raise ValueError("boom in map")
    time.sleep(0.05)
    return 1.0

def each_fn(portfolio: Data, shared: Data, params: Params, arg: object) -> object:
    if portfolio.portfolio_id == "P2":
        return lambda: None  # unpicklable return across worker boundary
    return Results(out=pd.DataFrame({"item_id": ["X"], "value": [1.0]}))

def decide_group(group: trellis.Group[Data], shared: Data, params: Params) -> trellis.Decisions:
    if params.mode == "map_fail":
        group.map_portfolios(map_fn)
    return group.decide_each(each_fn)
"""
    loaded = _temp_model(tmp_path, on_path, monkeypatch, "toy_pool_runner_err", source)
    pids = ["P1", "P2", "P3", "P4"]
    data = testing.data(loaded.data, portfolios=frame(declared(loaded.data)["portfolios"], *({"portfolio_id": pid} for pid in pids)), portfolio_ids=pids)

    map_err = decide_all(loaded, loaded.params.model_validate({"mode": "map_fail"}), data, pids, workers=2)
    assert all(not o.accepted and "ValueError: boom in map" in o.reasons[0] for o in map_err.outcomes)

    isolated = decide_all(loaded, loaded.params.model_validate({"mode": "unpicklable"}), data, pids, workers=2)
    status = {o.portfolio_id: o.accepted for o in isolated.outcomes}
    assert status == {"P1": True, "P2": False, "P3": True, "P4": True}


@pytest.mark.parametrize(
    ("where", "workers"),
    [
        ("prepare_shared", 1),
        ("plan", 1),
        ("prepare_portfolio", 1),
        ("prepare_portfolio", 2),
        ("decide", 1),
        ("decide", 2),
        ("decide_group", 1),
        ("decide_group", 2),
        ("decide_group_worker", 2),
        ("decide_each", 1),
        ("decide_each", 2),
    ],
)
def test_blocked_io_raises_contract_error_in_parent_and_workers(tmp_path: Path, on_path: list[str], monkeypatch: pytest.MonkeyPatch, where: str, workers: int) -> None:
    source = """
import socket
import pandas as pd
import trellis

class Row(trellis.Row):
    portfolio_id: trellis.Id

class Out(trellis.Row):
    item_id: trellis.Id
    value: float

class Params(trellis.Params):
    bad: str

class Data(trellis.Datasets):
    portfolios = trellis.Dataset("portfolios", Row, source="file", query="p.csv", key=("portfolio_id",))

class Results(trellis.Results):
    out = trellis.Table(Out, key=("item_id",))

def _attempt_io() -> None:
    socket.getaddrinfo("contoso.invalid", 80)

def prepare_shared(data: Data, params: Params) -> Data:
    if params.bad == "prepare_shared":
        _attempt_io()
    return data

def prepare_portfolio(data: Data, shared: Data, params: Params) -> Data:
    if params.bad == "prepare_portfolio":
        _attempt_io()
    return data

def plan(data: Data, shared: Data, params: Params) -> trellis.Plan:
    if params.bad == "plan":
        _attempt_io()
    if params.bad == "decide_group_worker":
        return trellis.Plan.groups({"G1": ["P1"], "G2": ["P2"]})
    if params.bad in ("decide_group", "decide_each"):
        return trellis.Plan.group("G1", data.portfolio_ids or [])
    return trellis.Plan.parallel(data.portfolio_ids or [])

def decide(portfolio: Data, shared: Data, params: Params) -> Results:
    if params.bad == "decide":
        _attempt_io()
    return Results(out=pd.DataFrame({"item_id": ["X"], "value": [1.0]}))

def each_fn(portfolio: Data, shared: Data, params: Params, arg: object) -> Results:
    if params.bad == "decide_each":
        _attempt_io()
    return Results(out=pd.DataFrame({"item_id": ["X"], "value": [1.0]}))

def decide_group(group: trellis.Group[Data], shared: Data, params: Params) -> trellis.Decisions:
    if params.bad in ("decide_group", "decide_group_worker"):
        _attempt_io()
    return group.decide_each(each_fn)
"""
    loaded = _temp_model(tmp_path, on_path, monkeypatch, f"toy_audit_{where}_{workers}", source)
    pids = ["P1", "P2"]
    data = testing.data(loaded.data, portfolios=frame(declared(loaded.data)["portfolios"], *({"portfolio_id": pid} for pid in pids)), portfolio_ids=pids)

    with pytest.raises(RuntimeContractError, match=r"blocked I/O event socket\.getaddrinfo"):
        decide_all(loaded, loaded.params.model_validate({"bad": where}), data, pids, workers=workers)


def _group_raise_or_reject(portfolio: float, shared: object, params: object, arg: object) -> trellis.Results:  # noqa: ARG001
    if portfolio == 1.0:
        reason = "held back"
        raise trellis.Reject(reason)
    if portfolio == 2.0:
        msg = "failed here"
        raise RuntimeError(msg)
    return trellis.Results()


def _group_contract_error(portfolio: float, shared: object, params: object, arg: object) -> trellis.Results:  # noqa: ARG001
    socket.getaddrinfo("contoso.invalid", 80)
    return trellis.Results()


def test_group_earlier_is_lazy_and_in_process_run_logs_portfolio_id_and_reraises_contract_error(caplog: pytest.LogCaptureFixture) -> None:
    calls = 0

    def make_earlier() -> Tables:
        nonlocal calls
        calls += 1
        return Tables({})

    group: Group[trellis.Datasets, float] = Group("G1", ["P1", "P2"], portfolios={"P1": 1.0, "P2": 2.0}, data=lambda: trellis.Datasets({}), earlier=make_earlier)
    assert "<lazy>" in repr(group)
    assert calls == 0

    with caplog.at_level(logging.INFO, logger="trellis"):
        decisions = group.decide_each(_group_raise_or_reject)
    assert calls == 0  # decide_each never evaluated group.earlier
    assert decisions.failed["P1"] == ["held back"]
    assert "RuntimeError: failed here" in decisions.failed["P2"][0]
    assert any(r.levelno == logging.INFO and "rejected P1" in r.getMessage() for r in caplog.records)
    assert any(r.levelno == logging.ERROR and "could not decide P2" in r.getMessage() for r in caplog.records)

    _ = group.earlier
    _ = group.earlier
    assert calls == 1  # cached_property invokes factory once

    with engine.auditing_no_io(), pytest.raises(RuntimeContractError, match="blocked I/O"):
        group.decide_each(_group_contract_error)
