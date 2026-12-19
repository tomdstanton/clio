"""Build interactive `xy` benchmark charts and Markdown tables from `docs/assets/benchmarks/`."""

import base64
import html
import importlib.resources
import json
import re
from pathlib import Path
from typing import Any, ClassVar, final

import xy

from clio.markdown import MarkdownWriter


@final
class BenchmarkCharts:
    """Interactive `xy` chart and Markdown table builders consumed by `docs/benchmarks.md`."""

    ASSETS_DIR: ClassVar[Path] = Path(__file__).resolve().parent.parent / "docs" / "assets" / "benchmarks"
    _SCRIPT_CLOSE_RE: ClassVar[re.Pattern[str]] = re.compile(r"</script", re.IGNORECASE)
    _HOT_PATH_MAX_BUDGET_US: ClassVar[float] = 250.0

    @classmethod
    def _load_json(cls, filename: str, assets_dir: Path | None = None) -> dict[str, Any]:
        root = cls.ASSETS_DIR if assets_dir is None else assets_dir
        return json.loads((root / filename).read_text(encoding="utf-8"))

    @staticmethod
    def _live_theme() -> Any:
        return xy.theme(
            background="var(--clio-chart-bg, #ffffff)",
            plot_background="var(--clio-chart-plot, #faf8ff)",
            grid_color="var(--clio-chart-grid, #e2e8f0)",
            axis_color="var(--clio-chart-axis, #cbd5e1)",
            text_color="var(--clio-chart-text, #334155)",
        )

    @classmethod
    def runtime_script_html(cls) -> str:
        """Return an inline script that loads the `xy` standalone bundle once per window."""
        bundle_js = importlib.resources.files("xy").joinpath("static/standalone.js").read_text(encoding="utf-8")
        safe_js = cls._SCRIPT_CLOSE_RE.sub(r"<\\/script", bundle_js)
        return (
            '<script data-clio-xy-runtime="1">'
            f"if(!window.xy){{{safe_js};window.xy=xy;}}"
            "if(window.__clioSyncXyCharts){window.__clioSyncXyCharts();}"
            "</script>"
        )

    @classmethod
    def _render_card(cls, chart: Any, chart_id: str, *, include_bundle: bool = False) -> str:
        spec, blob = chart.figure().build_payload()
        escaped_spec = html.escape(json.dumps(spec, separators=(",", ":")), quote=True)
        b64_blob = base64.b64encode(blob).decode("ascii")
        card = (
            '<div class="clio-xy-card">'
            f'<div id="{chart_id}" class="clio-xy-chart" '
            f'data-xy-spec="{escaped_spec}" data-xy-blob="{b64_blob}"></div>'
            "</div>"
        )
        return f"{card}\n{cls.runtime_script_html()}" if include_bundle else card

    @classmethod
    def _extract_metrics(cls, assets_dir: Path | None = None) -> list[dict[str, Any]]:
        summary = cls._load_json("summary.json", assets_dir)
        bench = cls._load_json("pytest_benchmark.json", assets_dir)
        by_id: dict[str, dict[str, Any]] = {}
        for entry in bench.get("benchmarks", ()):
            extra = entry.get("extra_info") or {}
            case_id = extra.get("case_id")
            if isinstance(case_id, str):
                by_id[case_id] = entry

        rows: list[dict[str, Any]] = []
        for case in summary.get("cases", ()):
            entry = by_id[case["case_id"]]
            stats = entry["stats"]
            data = sorted(stats.get("data") or ())
            if data:
                p95_us = data[min(len(data) - 1, int(len(data) * 0.95))] * 1_000_000.0
            else:
                p95_us = (stats["q3"] + stats["stddev"]) * 1_000_000.0
            rows.append(
                {
                    **case,
                    "median_us": float(stats["median"]) * 1_000_000.0,
                    "mean_us": float(stats["mean"]) * 1_000_000.0,
                    "min_us": float(stats["min"]) * 1_000_000.0,
                    "p95_us": float(p95_us),
                    "ops_per_sec": float(stats["ops"]),
                }
            )
        return rows

    @classmethod
    def environment_admonition_md(cls, assets_dir: Path | None = None) -> str:
        """Render the run-environment callout box from committed benchmark metadata."""
        summary = cls._load_json("summary.json", assets_dir)
        bench = cls._load_json("pytest_benchmark.json", assets_dir)
        machine = bench.get("machine_info", {})
        cpu_brand = str(machine.get("cpu", {}).get("brand_raw", "")).strip()
        lines = [
            f"- **Python**: `{summary['python_version']}`",
            f"- **Platform**: `{summary['platform']}`",
        ]
        if cpu_brand:
            lines.append(f"- **CPU**: `{cpu_brand}`")
        lines.append("- **Suite**: `benchmarks/bench_clio.py` (`just bench` / `just bench --update`)")
        return MarkdownWriter().admonition("info", "Run Environment", lines).render()

    @classmethod
    def _latency_bar_card(
        cls,
        rows: list[dict[str, Any]],
        *,
        chart_id: str,
        title: str,
        height: int,
        include_bundle: bool = False,
    ) -> str:
        # Descending order puts the fastest benchmark at the top of the horizontal bar chart.
        ordered = sorted(rows, key=lambda r: float(r["median_us"]), reverse=True)
        labels = [str(r.get("short_label") or r["name"]) for r in ordered]
        medians = [round(float(r["median_us"]), 2) for r in ordered]
        p95s = [round(float(r["p95_us"]), 2) for r in ordered]
        max_us = max((*medians, *p95s, 1.0))

        chart = xy.bar_chart(
            xy.bar(
                labels,
                [medians, p95s],
                orientation="horizontal",
                mode="grouped",
                series=["Median (µs)", "P95 (µs)"],
                colors=["#8b5cf6", "#06b6d4"],
                width=0.72,
                corner_radius=3.5,
                opacity=0.92,
            ),
            xy.x_axis(label="Latency (µs, lower is better)", domain=(0.0, max_us * 1.15)),
            xy.y_axis(grid=False),
            xy.legend(loc="outside top"),
            xy.tooltip(show=True),
            xy.modebar(show=False),
            cls._live_theme(),
            title=title,
            width="100%",
            height=height,
            navigation=False,
        )
        return cls._render_card(chart, chart_id, include_bundle=include_bundle)

    @classmethod
    def hot_path_latency_html(cls, *, include_bundle: bool = True, assets_dir: Path | None = None) -> str:
        """Render the horizontal grouped Median/P95 chart for hot-path runtime, build, and JSON benchmarks."""
        rows = [r for r in cls._extract_metrics(assets_dir) if float(r["max_median_us"]) <= cls._HOT_PATH_MAX_BUDGET_US]
        return cls._latency_bar_card(
            rows,
            chart_id="clio-chart-hot-path",
            title="Hot-Path Runtime, Route Indexing & Binary JSON Latency (µs)",
            height=410,
            include_bundle=include_bundle,
        )

    @classmethod
    def compile_and_docs_html(cls, *, include_bundle: bool = False, assets_dir: Path | None = None) -> str:
        """Render the horizontal grouped Median/P95 chart for cold compilation and full-doc generation."""
        rows = [r for r in cls._extract_metrics(assets_dir) if float(r["max_median_us"]) > cls._HOT_PATH_MAX_BUDGET_US]
        return cls._latency_bar_card(
            rows,
            chart_id="clio-chart-compile-docs",
            title="One-Time Cold Compilation & Full Documentation Rendering (µs)",
            height=270,
            include_bundle=include_bundle,
        )

    @classmethod
    def footprint_html(cls, *, include_bundle: bool = False, assets_dir: Path | None = None) -> str:
        """Render the horizontal stacked memory chart comparing frozen slotted specs vs unslotted `__dict__` overhead."""
        footprints = list(cls._load_json("summary.json", assets_dir).get("footprints", ()))
        # Descending order puts the smallest footprint at the top of the horizontal bar chart.
        footprints.sort(key=lambda fp: (int(fp["size_bytes"]), str(fp["struct_name"])), reverse=True)

        labels = [str(fp["struct_name"]) for fp in footprints]
        slotted = [int(fp["size_bytes"]) for fp in footprints]
        saved = [max(0, int(fp["unslotted_size_bytes"]) - int(fp["size_bytes"])) for fp in footprints]
        max_bytes = max((int(fp["unslotted_size_bytes"]) for fp in footprints), default=1)

        chart = xy.bar_chart(
            xy.bar(
                labels,
                [slotted, saved],
                orientation="horizontal",
                mode="stacked",
                series=["Frozen Slotted (Bytes)", "Avoided __dict__ Overhead (Bytes)"],
                colors=["#8b5cf6", "#06b6d4"],
                width=0.72,
                corner_radius=3.0,
                opacity=0.9,
            ),
            xy.x_axis(
                label="Shallow Instance Memory Footprint (Bytes, lower is better)",
                domain=(0.0, float(max_bytes) * 1.12),
            ),
            xy.y_axis(grid=False),
            xy.legend(loc="outside top"),
            xy.tooltip(show=True),
            xy.modebar(show=False),
            cls._live_theme(),
            title="Frozen Slotted Specification Memory Footprint vs Standard @dataclass",
            width="100%",
            height=580,
            navigation=False,
        )
        return cls._render_card(chart, "clio-chart-footprints", include_bundle=include_bundle)

    @classmethod
    def metrics_table_md(cls, assets_dir: Path | None = None) -> str:
        """Render the full 12-benchmark Markdown summary table from committed JSON assets."""
        rows = [
            (
                f"**{r['name']}**<br><small>{r['description']}</small>",
                f"`{r['category']}`",
                f"`{r['median_us']:.2f}`",
                f"`{r['mean_us']:.2f}`",
                f"`{r['p95_us']:.2f}`",
                f"`{r['min_us']:.2f}`",
                f"`{r['ops_per_sec']:,.0f}`",
                f"`<= {r['max_median_us']:.0f}`",
            )
            for r in cls._extract_metrics(assets_dir)
        ]
        return (
            MarkdownWriter()
            .table(
                (
                    "Benchmark",
                    "Category",
                    "Median (µs)",
                    "Mean (µs)",
                    "P95 (µs)",
                    "Min (µs)",
                    "Throughput (ops/s)",
                    "Budget (µs)",
                ),
                rows,
                alignments=("left", "left", "right", "right", "right", "right", "right", "right"),
            )
            .render()
        )

    @classmethod
    def footprints_table_md(cls, assets_dir: Path | None = None) -> str:
        """Render the 21-dataclass frozen slotted memory footprint Markdown table."""
        footprints = cls._load_json("summary.json", assets_dir).get("footprints", ())
        rows = []
        for fp in footprints:
            slotted_b = int(fp["size_bytes"])
            unslotted_b = int(fp["unslotted_size_bytes"])
            pct_saved = round(100.0 * (unslotted_b - slotted_b) / unslotted_b) if unslotted_b > 0 else 0
            rows.append(
                (
                    f"[`{fp['struct_name']}`][{fp['module_name']}.{fp['struct_name']}]",
                    f"`{fp['module_name']}`",
                    f"`{slotted_b}`",
                    f"`{unslotted_b}`",
                    f"`-{pct_saved}%`",
                    "`Yes`" if fp["is_frozen"] else "`No`",
                    "`Yes`" if fp["has_slots"] else "`No`",
                    str(fp["role"]),
                )
            )
        return (
            MarkdownWriter()
            .table(
                (
                    "Dataclass",
                    "Module",
                    "Slotted (B)",
                    "Unslotted (B)",
                    "Saved",
                    "Frozen",
                    "Slotted",
                    "Role",
                ),
                rows,
                alignments=("left", "left", "right", "right", "right", "center", "center", "left"),
            )
            .render()
        )
