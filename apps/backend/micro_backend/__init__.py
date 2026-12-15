"""CDEPilot0002 Micro Agent backend: lifecycle + configuration adapter around the upstream CHAI engine.

It does not implement an agent loop, tool dispatch or context management (AC-03/AC-04): every
run is executed by the vendored upstream ``chai_host`` (Deep Agents / LangGraph).
"""
__version__ = "1.0.0-rc.4"
