"""Lanyard's evaluation (SPEC-23, architecture section 24, ADR-0042).

Every case enters a running stack through the signed test email adapter, is followed until its
route is stable, and is read back from the case record. Deterministic evaluators decide the
merge gates (wrong-Ready, route, fields, evidence, citations, tool path, leakage, security);
DeepEval's judged scores are reported only. Results go to a Langfuse experiment and to
`eval/reports/latest.md`.
"""

from __future__ import annotations

__all__: list[str] = []
