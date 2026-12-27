"""QA-02 sole runtime / AC-03 AC-04: static guards over the product code."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PRODUCT = [ROOT / "apps" / "backend", ROOT / "packages" / "profile-manager", ROOT / "packages" / "agent-contract",
           ROOT / "apps" / "web" / "src", ROOT / "apps" / "desktop" / "src-tauri" / "src"]
AGENT_LOOP = re.compile(r"\b(create_deep_agent|create_react_agent|StateGraph|AgentExecutor|ToolNode)\b")


ENGINE_DIR = ROOT / "apps" / "backend" / "micro_backend" / "engine"


def files(*, include_engine: bool = True):
    for base in PRODUCT:
        for f in base.rglob("*"):
            if f.suffix in (".py", ".ts", ".tsx", ".rs") and "node_modules" not in f.parts and "__pycache__" not in f.parts:
                if not include_engine and ENGINE_DIR in f.parents:
                    continue
                yield f


def test_agent_loop_only_inside_the_internalized_engine():
    hits = [str(f.relative_to(ROOT)) for f in files(include_engine=False)
            if AGENT_LOOP.search(f.read_text(encoding="utf-8", errors="ignore"))]
    assert hits == [], f"agent loop / dispatch outside micro_backend/engine: {hits}"
    engine = (ENGINE_DIR / "agent.py").read_text(encoding="utf-8")
    assert "create_deep_agent" in engine


def test_product_code_never_imports_test_mocks():
    pat = re.compile(r"(mock_llm|mock_backend|tests[./]fixtures)")
    hits = [str(f.relative_to(ROOT)) for f in files() if pat.search(f.read_text(encoding="utf-8", errors="ignore"))]
    assert hits == [], hits


def test_no_chai_host_or_qbpilot0001_dependency():
    pat = re.compile(r"\b(chai_host|QBPilot0001)\b")
    hits = [
        str(f.relative_to(ROOT))
        for f in files()
        if f.suffix in (".py", ".ts", ".tsx") and pat.search(f.read_text(encoding="utf-8", errors="ignore"))
    ]
    assert hits == [], f"forbidden external dependency reference found: {hits}"
    assert not (ROOT / "packages" / "common-engine").exists()
    assert not (ROOT / "upstream").exists()
    assert not (ROOT / "apps" / "web" / "src" / "chai").exists()
