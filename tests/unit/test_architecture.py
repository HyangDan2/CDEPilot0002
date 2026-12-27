"""QA-02 sole runtime / AC-03 AC-04: static guards over the product code."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PRODUCT = [ROOT / "apps" / "backend", ROOT / "packages" / "profile-manager", ROOT / "packages" / "agent-contract",
           ROOT / "apps" / "web" / "src", ROOT / "apps" / "desktop" / "src-tauri" / "src"]
AGENT_LOOP = re.compile(r"\b(create_deep_agent|create_react_agent|StateGraph|AgentExecutor|ToolNode)\b")


def files():
    for base in PRODUCT:
        if not base.exists():
            continue
        for f in base.rglob("*"):
            if f.suffix in (".py", ".ts", ".tsx", ".rs") and "node_modules" not in f.parts and "__pycache__" not in f.parts:
                yield f


def test_agent_loop_never_in_product_adapter_code():
    hits = [str(f.relative_to(ROOT)) for f in files()
            if AGENT_LOOP.search(f.read_text(encoding="utf-8", errors="ignore"))]
    assert hits == [], f"agent loop / dispatch must live only in installed chai_host, not product code: {hits}"


def test_product_code_never_imports_test_mocks():
    pat = re.compile(r"(mock_llm|mock_backend|tests[./]fixtures)")
    hits = [str(f.relative_to(ROOT)) for f in files() if pat.search(f.read_text(encoding="utf-8", errors="ignore"))]
    assert hits == [], hits


def test_vendor_artifacts_and_zero_patch_invariants():
    spec = importlib.util.spec_from_file_location("verify_vendor", ROOT / "scripts" / "vendor" / "verify_vendor.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    errors = mod.verify(ROOT)
    assert errors == [], f"vendor verification failed: {errors}"
