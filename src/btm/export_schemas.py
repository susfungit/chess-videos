"""Export the versioned JSON Schemas for every artifact contract.

Usage: .venv/bin/python -m btm.export_schemas
"""
from __future__ import annotations

import json
from pathlib import Path

from btm import SCHEMA_VERSION
from btm.config import ProductionConfig
from btm.models import AnalysisDoc, EvidenceDoc, GameDoc, MomentsDoc, VariationsDoc
from btm.models.content_docs import CheckReport, CommentaryDoc, HistoricalFactsDoc, NarrativeDoc
from btm.models.agent_docs import (
    AgentTracesDoc,
    CollaborationDoc,
    ExplorerDoc,
    InvestigationsDoc,
)
from btm.models.media_docs import AudioDoc, ReportDoc, StoryboardDoc, TimelineDoc

_CONTRACTS = {
    # Phase 3
    "collaboration": CollaborationDoc,
    "investigations": InvestigationsDoc,
    "explorer": ExplorerDoc,
    "agent_traces": AgentTracesDoc,
    "configuration": ProductionConfig,
    "game": GameDoc,
    "analysis": AnalysisDoc,
    "evidence": EvidenceDoc,
    "moments": MomentsDoc,
    "variations": VariationsDoc,
    "historical_facts": HistoricalFactsDoc,
    "narrative": NarrativeDoc,
    "commentary": CommentaryDoc,
    "check_report": CheckReport,
    "storyboard": StoryboardDoc,
    "audio": AudioDoc,
    "timeline": TimelineDoc,
    "report": ReportDoc,
}


def export(out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, model in _CONTRACTS.items():
        schema = model.model_json_schema()
        schema["$id"] = f"{SCHEMA_VERSION}/{name}.schema.json"
        path = out_dir / f"{name}.schema.json"
        path.write_text(json.dumps(schema, indent=2) + "\n")
        written.append(path)
    return written


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[2] / "schemas" / SCHEMA_VERSION
    for p in export(root):
        print(p)
