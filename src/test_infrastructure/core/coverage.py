from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class CoverageItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    count: int = 0
    covered: int = 0
    percent: float = 0.0


class FileCoverage(BaseModel):
    model_config = ConfigDict(frozen=True)

    filename: str
    lines: CoverageItem = Field(default_factory=CoverageItem)
    functions: CoverageItem = Field(default_factory=CoverageItem)
    regions: CoverageItem = Field(default_factory=CoverageItem)


class CoverageSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    lines: CoverageItem = Field(default_factory=CoverageItem)
    functions: CoverageItem = Field(default_factory=CoverageItem)
    regions: CoverageItem = Field(default_factory=CoverageItem)
    files: list[FileCoverage] = Field(default_factory=list)

    def format_readable(self) -> str:
        lines = [
            "Coverage Summary:",
            (
                f"  Lines:     {self.lines.covered}/{self.lines.count} "
                f"({self.lines.percent:.1f}%)"
            ),
            (
                f"  Functions: {self.functions.covered}/{self.functions.count} "
                f"({self.functions.percent:.1f}%)"
            ),
            (
                f"  Regions:   {self.regions.covered}/{self.regions.count} "
                f"({self.regions.percent:.1f}%)"
            ),
        ]
        if self.files:
            lines.append("\nFile Details:")
            for f in self.files:
                rel = Path(f.filename).name
                lines.append(
                    f"  - {rel}: lines {f.lines.percent:.1f}%, "
                    f"funcs {f.functions.percent:.1f}%"
                )
        return "\n".join(lines)


def parse_llvm_cov_json(json_str: str) -> CoverageSummary:
    """Parses cargo-llvm-cov summary JSON into CoverageSummary."""
    try:
        data = json.loads(json_str)
    except json.JSONDecodeError:
        return CoverageSummary()

    export_data = data.get("data", [])
    if not export_data:
        return CoverageSummary()

    first_export = export_data[0]
    totals = first_export.get("totals", {})

    lines = CoverageItem(
        count=int(totals.get("lines", {}).get("count", 0)),
        covered=int(totals.get("lines", {}).get("covered", 0)),
        percent=float(totals.get("lines", {}).get("percent", 0.0)),
    )
    functions = CoverageItem(
        count=int(totals.get("functions", {}).get("count", 0)),
        covered=int(totals.get("functions", {}).get("covered", 0)),
        percent=float(totals.get("functions", {}).get("percent", 0.0)),
    )
    regions = CoverageItem(
        count=int(totals.get("regions", {}).get("count", 0)),
        covered=int(totals.get("regions", {}).get("covered", 0)),
        percent=float(totals.get("regions", {}).get("percent", 0.0)),
    )

    files_cov: list[FileCoverage] = []
    for f_info in first_export.get("files", []):
        f_summary = f_info.get("summary", {})
        files_cov.append(
            FileCoverage(
                filename=f_info.get("filename", ""),
                lines=CoverageItem(
                    count=int(f_summary.get("lines", {}).get("count", 0)),
                    covered=int(f_summary.get("lines", {}).get("covered", 0)),
                    percent=float(f_summary.get("lines", {}).get("percent", 0.0)),
                ),
                functions=CoverageItem(
                    count=int(f_summary.get("functions", {}).get("count", 0)),
                    covered=int(f_summary.get("functions", {}).get("covered", 0)),
                    percent=float(f_summary.get("functions", {}).get("percent", 0.0)),
                ),
                regions=CoverageItem(
                    count=int(f_summary.get("regions", {}).get("count", 0)),
                    covered=int(f_summary.get("regions", {}).get("covered", 0)),
                    percent=float(f_summary.get("regions", {}).get("percent", 0.0)),
                ),
            )
        )

    return CoverageSummary(
        lines=lines,
        functions=functions,
        regions=regions,
        files=files_cov,
    )
