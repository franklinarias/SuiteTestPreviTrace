"""SLO evaluation, HTML executive report generation, and baseline comparison."""

from stress.report.compare import compare_runs
from stress.report.html_report import render_html_report
from stress.report.slo_evaluator import evaluate_run

__all__ = ["compare_runs", "evaluate_run", "render_html_report"]
