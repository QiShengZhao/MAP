"""Commerce integration cases retained after Thor owner-test migration."""
import ast
from datetime import datetime
from pathlib import Path
import pytest
from thor.engine.contracts import (ApprovalRule, CandidateAction, ContractError,
                                  EvalCase, EvalSuite, ExpectedEffect, Expr,
                                  Playbook, Snapshot, ToolSpec, Trigger)
from thor.engine.eval import scoring as scoring_registry
from thor.engine.eval.runner import DecisionRecord
from thor.engine.registry import ToolRegistry
from thor.engine.rsi.guard import (ProtectedResource, RSIChangeKind,
                                  RSIPermissionError, RSIProposal)
from thor.engine.rsi.levels import SelfImproveLevel
from thor.engine.rsi.pacing import DeploymentRecord, PacingContext, PacingPolicy
from thor.engine.rsi.text_path import PromptVariant, apply_prompt_variant


async def test_commerce_run_lb_round_end_to_end_applied():
    from integration.commerce.packs.prompt_variants import run_lb_round

    result = await run_lb_round(human_confirmed=True)
    assert result.applied is True
    assert result.reason == "applied"
    assert result.variant.version == 2
    assert result.rollback_to_version == 1


async def test_commerce_run_lb_round_without_confirmation_raises():
    from integration.commerce.packs.prompt_variants import run_lb_round

    with pytest.raises(RSIPermissionError, match="human"):
        await run_lb_round(human_confirmed=False)
