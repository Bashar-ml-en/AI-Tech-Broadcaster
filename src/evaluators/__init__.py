"""
Evaluator sub-agents: they watch the publishing agents and grade them.

- performance:   daily; growth pace vs the 90-day plan, week-over-week views, engagement,
                 and which format / hook pattern is pulling results up or down.
- agent_health:  daily; grades each pipeline stage (curation, scripting, hooks, quality gate,
                 rendering, publishing, AI budget) and escalates a stage failing two days running.
- strategist:    weekly; turns the scorecards into small, bounded changes (format mix) and
                 proposals for anything larger.

`run_daily()` / `run_weekly()` write a scorecard to storage/reports/ and send a short summary
to the admin's private Telegram chat. They only read data and never publish.
"""

from src.evaluators.runner import run_daily, run_weekly  # noqa: F401
