"""Pure decision for checkout trust. No inspection, I/O, or effect execution.

Only a trusted caller may turn independent user input into Approval and supply
fresh host observations. This module cannot authenticate either source or sandbox
an operation. See checkout-trust.md for the caller contract.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Literal


EffectKind = Literal["execute", "write", "network", "publish"]
Decision = Literal["unbound", "unavailable", "binding-mismatch", "effect-denied",
                   "isolation-required", "allowed"]
_EFFECT_KINDS = {"execute", "write", "network", "publish"}
_OID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})")


@dataclass(frozen=True)
class Binding:
    worktree: str
    base_commit: str
    workflow_blob: str
    generation: int


@dataclass(frozen=True)
class Effect:
    kind: EffectKind
    scope: str


@dataclass(frozen=True)
class Approval:
    binding: Binding
    grants: tuple[Effect, ...] = ()


def _valid_binding(binding: Binding | None) -> bool:
    if not isinstance(binding, Binding):
        return False
    if not all(isinstance(value, str) for value in
               (binding.worktree, binding.base_commit, binding.workflow_blob)):
        return False
    path = PurePosixPath(binding.worktree)
    return (path.root == "/" and str(path) == binding.worktree and ".." not in path.parts
            and "\0" not in binding.worktree
            and type(binding.generation) is int and binding.generation > 0
            and len(binding.base_commit) == len(binding.workflow_blob)
            and bool(_OID.fullmatch(binding.base_commit))
            and bool(_OID.fullmatch(binding.workflow_blob)))


def _valid_effects(effects: tuple[Effect, ...]) -> bool:
    return isinstance(effects, tuple) and all(
        isinstance(effect, Effect) and isinstance(effect.kind, str)
        and effect.kind in _EFFECT_KINDS and isinstance(effect.scope, str) and effect.scope.strip()
        for effect in effects
    )


def decide(*, observed: Binding | None, approval: Approval | None,
           requested: tuple[Effect, ...], isolation_verified: bool = False) -> Decision:
    """Check an exact operation's complete effect set against a fresh observation."""
    if not isinstance(approval, Approval) or not _valid_binding(approval.binding):
        return "unbound"
    if not _valid_binding(observed):
        return "unavailable"
    if observed != approval.binding:
        return "binding-mismatch"
    if (not requested or not _valid_effects(requested) or not _valid_effects(approval.grants)
            or not set(requested).issubset(approval.grants)):
        return "effect-denied"
    if len({effect.scope for effect in requested}) != 1:
        return "effect-denied"
    kinds = {effect.kind for effect in requested}
    if "publish" in kinds and "network" not in kinds:
        return "effect-denied"
    if "execute" in kinds and isolation_verified is not True:
        return "isolation-required"
    return "allowed"
