"""Regression tests for committed benchmark JSON assets and interactive `xy` chart builders."""

import importlib
import importlib.util
import json
from pathlib import Path

import pytest

ASSETS_DIR = Path(__file__).resolve().parent.parent / "docs" / "assets" / "benchmarks"

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("xy") is None,
    reason="xy is installed only in the docs dependency group",
)


class TestDocsBenchmarks:
    """Verify committed benchmark artifacts and interactive `xy` chart rendering."""

    def test_committed_benchmark_assets_exist(self) -> None:
        for name in ("pytest_benchmark.json", "summary.json"):
            path = ASSETS_DIR / name
            assert path.is_file(), f"Missing benchmark asset: {path}"
            assert path.stat().st_size > 0, f"Empty benchmark asset: {path}"

        bench = json.loads((ASSETS_DIR / "pytest_benchmark.json").read_text(encoding="utf-8"))
        summary = json.loads((ASSETS_DIR / "summary.json").read_text(encoding="utf-8"))
        assert len(bench.get("benchmarks", ())) == 12
        assert len(summary.get("cases", ())) == 12
        assert len(summary.get("footprints", ())) == 21
        for fp in summary["footprints"]:
            assert fp["is_frozen"] is True and fp["has_slots"] is True
            assert int(fp["unslotted_size_bytes"]) > int(fp["size_bytes"])

    def test_chart_builders_render_cards_and_tables(self) -> None:
        charts = importlib.import_module("benchmarks.charts").BenchmarkCharts

        hot_html = charts.hot_path_latency_html(include_bundle=True)
        compile_html = charts.compile_and_docs_html()
        footprint_html = charts.footprint_html()

        assert 'data-clio-xy-runtime="1"' in hot_html
        assert 'id="clio-chart-hot-path"' in hot_html
        assert 'id="clio-chart-compile-docs"' in compile_html
        assert 'id="clio-chart-footprints"' in footprint_html
        for card in (hot_html, compile_html, footprint_html):
            assert "data-xy-spec=" in card
            assert "data-xy-blob=" in card
            assert 'class="clio-xy-chart"' in card

        env_md = charts.environment_admonition_md()
        metrics_md = charts.metrics_table_md()
        footprints_md = charts.footprints_table_md()
        assert '!!! info "Run Environment"' in env_md
        assert "Median (µs)" in metrics_md and "Cold CommandSpec Compilation" in metrics_md
        assert "Slotted (B)" in footprints_md and "[`ScanPlan`][clio.parser.ScanPlan]" in footprints_md
