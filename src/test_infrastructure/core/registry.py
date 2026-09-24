from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from test_infrastructure.core.protocols import TestGenStrategy

if TYPE_CHECKING:
    from test_infrastructure.core.models import TestGenConfig

logger = logging.getLogger(__name__)

_STRATEGY_FACTORIES: dict[str, Callable[..., TestGenStrategy]] = {}


def register_strategy(
    name: str,
    factory: Callable[..., TestGenStrategy],
) -> None:
    """Register a strategy factory under a given name (case-insensitive)."""
    key = name.lower()
    _STRATEGY_FACTORIES[key] = factory
    logger.debug("Registered testgen strategy '%s'", key)


def get_strategy(name: str, **kwargs: Any) -> TestGenStrategy:
    """Retrieve and instantiate a strategy by name."""
    _ensure_builtins_registered()
    key = name.lower()
    factory = _STRATEGY_FACTORIES.get(key)
    if factory is None:
        available = list_strategies()
        raise ValueError(
            f"Unknown test generation strategy '{name}'. Available: {available}"
        )
    import inspect

    sig = inspect.signature(factory)
    filtered = {
        k: v
        for k, v in kwargs.items()
        if k in sig.parameters
        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    }
    return factory(**filtered)


def build_strategy(config: TestGenConfig) -> TestGenStrategy:
    """Retrieve and instantiate a strategy configured via TestGenConfig."""
    return get_strategy(config.strategy, **config.get_strategy_kwargs())


def list_strategies() -> list[str]:
    """Return sorted list of all registered strategy names."""
    _ensure_builtins_registered()
    return sorted(_STRATEGY_FACTORIES.keys())


def get_strategy_factories() -> dict[str, Callable[..., TestGenStrategy]]:
    """Return a copy of all registered strategy factories."""
    _ensure_builtins_registered()
    return dict(_STRATEGY_FACTORIES)


def _ensure_builtins_registered() -> None:
    if "rstest" not in _STRATEGY_FACTORIES:
        from test_infrastructure.rstest.strategy import RstestStrategy

        register_strategy("rstest", RstestStrategy)

    if "cando2" not in _STRATEGY_FACTORIES:
        from test_infrastructure.cando2.strategy import Cando2Strategy

        register_strategy("cando2", Cando2Strategy)
