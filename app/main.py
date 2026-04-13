from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional
from uuid import uuid4

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

app = FastAPI(title="Frontier Operator Phase 2")

raw_origins = os.getenv("ALLOWED_ORIGINS", "*")
allowed_origins = [origin.strip() for origin in raw_origins.split(",") if origin.strip()] or ["*"]
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

SESSIONS: Dict[str, Dict[str, Any]] = {}
ASSEMBLIES = [
    {
        "assembly_id": "ssu-alpha-001",
        "component_type": "smart_storage_unit",
        "name": "Fuel Depot Alpha",
        "world_position": {"system_id": "alpha-3", "x": 120, "y": 450, "z": -200, "label": "Fuel Depot Alpha", "source": "seed"},
    },
    {
        "assembly_id": "ssu-bravo-002",
        "component_type": "smart_storage_unit",
        "name": "Fuel Depot Bravo",
        "world_position": {"system_id": "alpha-3", "x": 600, "y": 470, "z": -210, "label": "Fuel Depot Bravo", "source": "seed"},
    },
    {
        "assembly_id": "gate-delta-002",
        "component_type": "smart_gate",
        "name": "Gate Delta",
        "world_position": {"system_id": "delta-2", "x": 500, "y": 80, "z": 10, "label": "Gate Delta", "source": "seed"},
    },
]


class WorldPosition(BaseModel):
    system_id: str
    x: int
    y: int
    z: int
    label: Optional[str] = None
    source: str = "manual"


class Target(BaseModel):
    component_type: Optional[str] = None
    assembly_id: Optional[str] = None
    world_position: Optional[WorldPosition] = None
    label: Optional[str] = None


class OperatorChatRequest(BaseModel):
    session_id: Optional[str] = None
    wallet_address: Optional[str] = None
    message: str
    selected_target: Optional[Target] = None


class AssemblyCallbackRequest(BaseModel):
    assembly_id: str
    event_type: str = Field(description="assembly_open|status_poll|command_sync")
    wallet_address: Optional[str] = None
    payload: Dict[str, Any] = Field(default_factory=dict)


def get_session(session_id: Optional[str]) -> tuple[str, Dict[str, Any]]:
    sid = session_id or str(uuid4())
    if sid not in SESSIONS:
        SESSIONS[sid] = {"current_target": None, "history": []}
    return sid, SESSIONS[sid]


def _resolve_by_coordinates(text: str) -> Optional[Dict[str, Any]]:
    match = re.search(r"([a-zA-Z0-9\-_]+):(\-?\d+),(\-?\d+),(\-?\d+)", text)
    if not match:
        return None
    system_id, x, y, z = match.group(1), int(match.group(2)), int(match.group(3)), int(match.group(4))
    for assembly in ASSEMBLIES:
        pos = assembly["world_position"]
        if pos["system_id"] == system_id and pos["x"] == x and pos["y"] == y and pos["z"] == z:
            return assembly
    return None


def resolve_target(text: str, explicit: Optional[Target]) -> Optional[Dict[str, Any]]:
    if explicit and explicit.assembly_id:
        for assembly in ASSEMBLIES:
            if assembly["assembly_id"] == explicit.assembly_id:
                return assembly

    by_coordinate = _resolve_by_coordinates(text)
    if by_coordinate:
        return by_coordinate

    lower = text.lower()
    for assembly in ASSEMBLIES:
        if assembly["name"].lower() in lower:
            return assembly
        if assembly["component_type"] == "smart_gate" and "gate" in lower and assembly["name"].lower().split()[0] in lower:
            return assembly

    # Generic label hints that intentionally avoid guessing across multiple matches
    if "fuel depot alpha" in lower:
        return next(a for a in ASSEMBLIES if a["assembly_id"] == "ssu-alpha-001")
    if "fuel depot bravo" in lower:
        return next(a for a in ASSEMBLIES if a["assembly_id"] == "ssu-bravo-002")
    return None


def build_plan(message: str, target: Dict[str, Any]) -> Dict[str, Any]:
    lower = message.lower()
    plan: Dict[str, Any] = {
        "target": target,
        "resolved_summary": f"Update {target['component_type']} at {target['world_position']['system_id']}:{target['world_position']['x']},{target['world_position']['y']},{target['world_position']['z']}",
        "warnings": [],
        "signing_actions": ["prepare_transaction_bundle"],
    }
    if "broker mode" in lower:
        plan.update({
            "command_family": "broker_mode",
            "intent": "enable_broker_mode",
            "policy": {"mode": "broker"},
        })
    elif "reserve" in lower:
        match = re.search(r"(\d+)\s*%", lower)
        reserve = int(match.group(1)) if match else 30
        plan.update({
            "command_family": "reserve_policy",
            "intent": "set_internal_reserve",
            "policy": {"reserve_pct": reserve},
        })
    elif "regional market" in lower or "below" in lower or "margin" in lower:
        nums = [int(x) for x in re.findall(r"(\d+)\s*%", lower)]
        offset = -nums[0] if nums else -4
        floor = nums[1] if len(nums) > 1 else 8
        plan.update({
            "command_family": "market_comparison",
            "intent": "price_against_regional_market",
            "policy": {
                "price_reference": "regional_market",
                "price_offset_pct": offset,
                "profit_floor_pct": floor,
            },
            "market_scope": {"reference_type": "nearest_regional_market"},
        })
    elif "toll" in lower:
        match = re.search(r"(\d+)\s*%", lower)
        delta = int(match.group(1)) if match else 10
        if "lower" in lower:
            delta = -delta
        plan.update({
            "command_family": "trade_route_policy",
            "intent": "adjust_gate_toll_for_trade_flow",
            "policy": {"neutral_toll_delta_pct": delta},
        })
    else:
        plan.update({
            "command_family": "advisory",
            "intent": "clarify_request",
            "policy": {},
        })
    return plan


@app.get("/health")
def health() -> Dict[str, Any]:
    return {
        "status": "ok",
        "service": "frontier-operator-phase2",
        "allowed_origins": allowed_origins,
    }


@app.get("/api/assemblies")
def list_assemblies() -> List[Dict[str, Any]]:
    return ASSEMBLIES


@app.post("/api/operator/chat")
def operator_chat(req: OperatorChatRequest) -> Dict[str, Any]:
    sid, session = get_session(req.session_id)
    target = resolve_target(req.message, req.selected_target)
    if not target and session.get("current_target") and any(p in req.message.lower() for p in ["same", "that", "it", "this"]):
        target = session["current_target"]

    if not target:
        return {
            "session_id": sid,
            "assistant_reply": "I need the exact Smart Assembly target. Give me the Smart Storage Unit, Smart Gate, or exact coordinates.",
            "clarification_required": True,
        }

    session["current_target"] = target
    session["history"].append({"role": "user", "message": req.message})
    plan = build_plan(req.message, target)
    session["draft_plan"] = plan
    return {
        "session_id": sid,
        "assistant_reply": f"Resolved target: {target['component_type']} at {target['world_position']['system_id']}:{target['world_position']['x']},{target['world_position']['y']},{target['world_position']['z']}. Review the draft action plan.",
        "clarification_required": False,
        "resolved_target": target,
        "draft_action_plan": plan,
    }


@app.post("/api/operator/approve")
def approve(req: Dict[str, Any]) -> Dict[str, Any]:
    sid = req.get("session_id")
    if not sid or sid not in SESSIONS or "draft_plan" not in SESSIONS[sid]:
        raise HTTPException(status_code=400, detail="No draft action plan found for session")
    plan = SESSIONS[sid]["draft_plan"]
    return {
        "status": "ready_for_eve_vault",
        "signable_action_bundle": {
            "bundle_type": "frontier_custom_dapp_action",
            "target_assembly_id": plan["target"]["assembly_id"],
            "component_type": plan["target"]["component_type"],
            "world_position": plan["target"]["world_position"],
            "action_plan": plan,
        },
    }


@app.post("/api/operator/reset-target")
def reset_target(req: Dict[str, Any]) -> Dict[str, Any]:
    sid = req.get("session_id")
    if sid in SESSIONS:
        SESSIONS[sid]["current_target"] = None
        SESSIONS[sid].pop("draft_plan", None)
    return {"status": "cleared"}


@app.post("/api/assembly/callback")
def assembly_callback(req: AssemblyCallbackRequest) -> Dict[str, Any]:
    assembly = next((a for a in ASSEMBLIES if a["assembly_id"] == req.assembly_id), None)
    if not assembly:
        raise HTTPException(status_code=404, detail="Assembly not found")
    return {
        "assembly_id": assembly["assembly_id"],
        "component_type": assembly["component_type"],
        "world_position": assembly["world_position"],
        "event_type": req.event_type,
        "operator_prompt": f"Connected to {assembly['component_type']} at {assembly['world_position']['system_id']}:{assembly['world_position']['x']},{assembly['world_position']['y']},{assembly['world_position']['z']}",
        "supported_commands": [
            "Enable broker mode",
            "Price against nearest Regional market",
            "Reserve 30% for internal use",
            "Lower Smart Gate toll for neutrals",
        ],
    }
