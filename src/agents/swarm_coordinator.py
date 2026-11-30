"""
Swarm Coordinator & Specialized Agents for AI Tech Broadcaster
Implements decoupled agent roles for harvesting, editorial scripting, synthesis, QA, and dispatch.
"""

import os
import logging
from typing import Dict, Any, List, Optional
from pathlib import Path

from src.agents.base_agent import BaseAgent

logger = logging.getLogger("swarm_coordinator")


class IngestionAgent(BaseAgent):
    """Responsible for monitoring feeds and scraping fresh AI announcements."""

    def __init__(self):
        super().__init__(name="IngestionAgent", role="AI Intelligence Harvester")

    def run(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        from src.pipeline import harvest_candidate_stories
        candidates = harvest_candidate_stories()
        return {
            "candidate_count": len(candidates),
            "candidates": candidates,
        }


class EditorialAgent(BaseAgent):
    """Responsible for CEO persona matching, narrative structuring, and semantic deduplication."""

    def __init__(self):
        super().__init__(name="EditorialAgent", role="Executive Scriptwriter & Deduplicator")

    def run(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        from src.pipeline import (
            curate_and_rank_stories,
            generate_canonical_script,
            route_format_briefs,
            fetch_story_content,
        )
        from src.semantic_memory import SemanticMemoryEngine

        candidates = payload.get("candidates", [])
        target_format = payload.get("target_format", "reel")
        curated = curate_and_rank_stories(candidates)

        if not curated:
            return {"selected_story": None, "reason": "No qualified stories after curation"}

        sem_engine = SemanticMemoryEngine()
        selected = None

        for cand in curated:
            headline = cand.get("headline", "")
            collided, match = sem_engine.check_semantic_collision(headline)
            if not collided:
                selected = cand
                break
            else:
                logger.info("[EditorialAgent] Skipping duplicate candidate '%s' (collided with #%s)", headline[:40], match.get("matched_post_id"))

        if not selected:
            selected = curated[0]  # Fallback to top story if all had soft collisions

        content = fetch_story_content(selected)
        script = generate_canonical_script(selected, content, format_target=target_format)
        briefs = route_format_briefs(script, selected, format_target=target_format)
        brief = briefs.get(target_format) or briefs.get("reel")

        from src.style_rotator import pick_style

        dry_run = bool(payload.get("dry_run", False))
        style = pick_style(
            platform=payload.get("platform", "instagram"),
            format_type=target_format,
            db_path=payload.get("db_path"),
            record=not dry_run,
        )

        if brief and isinstance(brief, dict):
            brief["style"] = style

        return {
            "selected_story": selected,
            "script": script,
            "brief": brief,
            "content": content,
            "style": style,
        }


class QualityAuditorAgent(BaseAgent):
    """Responsible for 8-point pre-flight quality gate and multimodal visual frame inspection."""

    def __init__(self):
        super().__init__(name="QualityAuditorAgent", role="Pre-Flight & Visual Gate Auditor")

    def run(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        from src.quality_gate import evaluate
        from src.publish_types import MediaRef

        post_record = payload.get("post_record", {})
        source_text = payload.get("source_text", "")
        media_refs = payload.get("media_refs", [])
        format_type = payload.get("format_type", "reel")

        eval_result = evaluate(
            post_record=post_record,
            source_text=source_text,
            media_refs=media_refs,
            format_type=format_type,
        )

        return {
            "passed": eval_result.get("passed", False),
            "composite_score": eval_result.get("composite_score", 0.0),
            "failed_checks": eval_result.get("failed_checks", []),
            "eval_result": eval_result,
        }


class DistributionAgent(BaseAgent):
    """Responsible for omnichannel publishing, rate limits, and delivery receipts."""

    def __init__(self):
        super().__init__(name="DistributionAgent", role="Omnichannel Dispatcher")

    def run(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        from src.dispatcher import dispatch_broadcast
        post_record = payload.get("post_record", {})
        media_refs = payload.get("media_refs", [])
        target_chats = payload.get("target_chats")

        dispatch_res = dispatch_broadcast(
            post_record=post_record,
            media_refs=media_refs,
            target_chats=target_chats,
        )

        return {
            "dispatch_result": dispatch_res,
        }


class CommunityManagerAgent(BaseAgent):
    """Responsible for comment ingestion, @Eraof_Ai brand-voice drafting, and Telegram approval queuing."""

    def __init__(self):
        super().__init__(name="CommunityManagerAgent", role="Brand-Voice Community Engagement Manager")

    def run(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        from src.community_engine import ingest_and_queue_comments
        from src.telegram_reply_gate import send_pending_reply_cards

        db_path = payload.get("db_path")
        allow_simulated = bool(payload.get("allow_simulated", False))
        limit_posts = int(payload.get("limit_posts", 20))
        send_cards = bool(payload.get("send_cards", True))
        card_limit = int(payload.get("card_limit", 5))
        client = payload.get("client")

        ingest_res = ingest_and_queue_comments(
            db_path=db_path,
            allow_simulated=allow_simulated,
            limit_posts=limit_posts,
            client=client,
        )

        cards: List[Dict[str, Any]] = []
        if send_cards:
            cards = send_pending_reply_cards(
                db_path=db_path,
                limit=card_limit,
                chat_id=payload.get("chat_id"),
                bot_token=payload.get("bot_token"),
                client=client,
            )

        return {
            "mode": os.getenv("COMMUNITY_MODE", "telegram_approval"),
            "ingest_summary": ingest_res,
            "queued": ingest_res.get("queued", 0),
            "cards_sent": len([c for c in cards if c.get("ok")]),
            "cards": cards,
        }


class InsightsAgent(BaseAgent):
    """Responsible for collecting live platform post metrics and feeding self-repair lessons."""

    def __init__(self):
        super().__init__(name="InsightsAgent", role="Live Audience Insights & Self-Repair Analyst")

    def run(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        from src.insights_collector import collect_recent_insights
        from src.repair_engine import run_repair_cycle

        days = int(payload.get("days", 7))
        db_path = payload.get("db_path")
        publish_mode = payload.get("publish_mode")
        run_repair = bool(payload.get("run_repair", True))
        client = payload.get("client")

        insights_res = collect_recent_insights(
            days=days,
            db_path=db_path,
            publish_mode=publish_mode,
            client=client,
        )

        repair_res: Optional[Dict[str, Any]] = None
        if run_repair:
            repair_res = run_repair_cycle(db_path=db_path) if db_path is not None else run_repair_cycle()

        return {
            "insights": insights_res,
            "metrics_written": insights_res.get("metrics_written", 0),
            "repair": repair_res,
        }


class SwarmCoordinator:
    """Orchestrates multi-agent execution pipeline across specialized agents."""

    def __init__(self):
        self.ingestion_agent = IngestionAgent()
        self.editorial_agent = EditorialAgent()
        self.quality_agent = QualityAuditorAgent()
        self.distribution_agent = DistributionAgent()
        self.community_agent = CommunityManagerAgent()
        self.insights_agent = InsightsAgent()

    def get_swarm_status(self) -> Dict[str, Any]:
        """Collect status telemetry across all swarm agents."""
        return {
            "ingestion": self.ingestion_agent.get_status(),
            "editorial": self.editorial_agent.get_status(),
            "quality": self.quality_agent.get_status(),
            "distribution": self.distribution_agent.get_status(),
            "community": self.community_agent.get_status(),
            "insights": self.insights_agent.get_status(),
        }
