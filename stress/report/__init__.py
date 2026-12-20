"""SLO evaluation, HTML executive report generation, time-series parsing, and baseline comparison."""

from stress.report.compare import compare_runs
from stress.report.html_report import render_html_report
from stress.report.slo_evaluator import evaluate_run
from stress.report.timeseries import clear_timeseries_cache, load_run_timeseries, parse_run_failures

__all__ = [
    "clear_timeseries_cache",
    "compare_runs",
    "evaluate_run",
    "load_run_timeseries",
    "parse_run_failures",
    "render_html_report",
]
