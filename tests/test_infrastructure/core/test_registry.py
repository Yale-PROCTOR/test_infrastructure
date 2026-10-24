from __future__ import annotations

import abc
from pathlib import Path
from typing import Any, Literal, override

import pytest

from test_infrastructure.core.models import EvaluationResult
from test_infrastructure.core.protocols import TestGenStrategy
from test_infrastructure.core.registry import (
    get_strategy,
    list_strategies,
    register_strategy,
)
from test_infrastructure.rstest.strategy import RstestStrategy


class DummyStrategy(TestGenStrategy):
    @property
    @override
    def name(self) -> str:
        return "dummy"

    @classmethod
    @override
    def add_cli_arguments(cls, parser: Any) -> None:
        pass

    @override
    def setup_workspace(
        self,
        project_dir: Path,
        timeout_s: float,
        initial_assets: Path | None = None,
        overwrite: bool = False,
        target_kind: Literal["lib", "bin"] | None = None,
        seed_placeholder_vector: bool = True,
    ) -> None:
        pass

    @override
    def evaluate(
        self,
        project_dir: Path,
        timeout_s: float,
        collect_coverage: bool = False,
    ) -> EvaluationResult:
        return EvaluationResult(passed=True, successes_count=1)

    @override
    def build_prompt(
        self,
        project_dir: Path,
        evaluation: EvaluationResult,
        attempt: int,
        min_coverage: float | None = None,
    ) -> str:
        return "prompt"

    @override
    def is_converged(
        self,
        evaluation: EvaluationResult,
        min_coverage: float | None = None,
    ) -> bool:
        return True

    @override
    def teardown(self, project_dir: Path) -> None:
        pass


def test_builtin_rstest_registered() -> None:
    strategies = list_strategies()
    assert "rstest" in strategies

    strat = get_strategy("rstest")
    assert isinstance(strat, RstestStrategy)
    assert strat.name == "rstest"


def test_builtin_cando2_registered() -> None:
    from test_infrastructure.cando2.strategy import Cando2Strategy

    strategies = list_strategies()
    assert "cando2" in strategies

    strat = get_strategy("cando2")
    assert isinstance(strat, Cando2Strategy)
    assert strat.name == "cando2"


def test_case_insensitive_get_strategy() -> None:
    strat = get_strategy("RSTEST")
    assert isinstance(strat, RstestStrategy)

    strat2 = get_strategy("CANDO2")
    assert strat2.name == "cando2"


def test_unknown_strategy_raises() -> None:
    with pytest.raises(ValueError, match="Unknown test generation strategy 'unknown'"):
        get_strategy("unknown")


def test_custom_strategy_registration() -> None:
    register_strategy("dummy", DummyStrategy)
    assert "dummy" in list_strategies()

    strat = get_strategy("dummy")
    assert isinstance(strat, DummyStrategy)
    assert strat.name == "dummy"


def test_strategy_abstract_cannot_instantiate() -> None:
    assert issubclass(TestGenStrategy, abc.ABC)
    with pytest.raises(
        TypeError, match="Can't instantiate abstract class TestGenStrategy"
    ):
        TestGenStrategy()  # type: ignore[abstract]
