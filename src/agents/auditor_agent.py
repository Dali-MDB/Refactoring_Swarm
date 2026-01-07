from dataclasses import dataclass
import os
from typing import Any, Dict, List

from src.schemas.agent_responses import AuditorResponse
from src.services.static_analyzer import static_analyzer_service
from src.services.llm_client import get_llm, get_model_config
from src.utils.logger import log_experiment, ActionType


SYSTEM_PROMPT = """You are an expert Python code auditor.

Your mission:
1. Discover all Python files in the target directory.
2. For each file, analyze its quality (using pylint results provided to you).
3. Identify bugs, code smells, and risky patterns.
4. Produce a clear, PRIORITIZED refactoring plan, focusing first on:
   - Runtime errors / exceptions
   - Logic bugs
   - Dangerous patterns
   - Then style and maintainability issues.

Output a structured summary and a refactoring plan that references files explicitly, e.g.:
- '1. [HIGH] file: foo.py - Fix missing return in function bar'
- '2. [MEDIUM] file: foo.py - Add docstring to class Baz'
- '3. [LOW] file: utils/helpers.py - Simplify nested if statements'
"""


@dataclass
class AuditorAgent:
    """Auditor agent using ChatOpenAI directly (compatible with langchain==0.1.10)."""

    # Name of the LLM model used (for logging and configuration)
    model_name: str = "meta-llama/llama-3.2-3b-instruct:free"

    def __post_init__(self) -> None:
        self.name = "Auditor_Agent"
        # Centralized LLM configuration (OpenRouter first, then Google)
        cfg = get_model_config()
        if cfg.get("model"):
            self.model_name = cfg["model"]
        self.llm = get_llm(model_name=self.model_name, temperature=0.1)

    def _find_python_files(self, target_dir: str) -> List[str]:
        python_files: List[str] = []
        for root, dirs, files in os.walk(target_dir):
            dirs[:] = [d for d in dirs if d not in ["__pycache__", ".git", "venv", "node_modules"]]
            for file in files:
                if file.endswith(".py"):
                    python_files.append(os.path.join(root, file))
        return python_files

    def run(self, target_dir: str, sandbox_dir: str) -> AuditorResponse:
        """
        Run static analysis on all Python files, then ask the LLM
        to turn the raw issues into a prioritized refactoring plan.
        """
        del sandbox_dir  # unused for now, kept for API compatibility

        files = self._find_python_files(target_dir)

        # Collect pylint results
        issues_summary_lines: List[str] = []
        scores: List[float] = []

        for path in files:
            analysis = static_analyzer_service.analyze(path)
            scores.append(analysis.score)
            if analysis.issues:
                for issue in analysis.issues[:10]:
                    rel_path = os.path.relpath(path, target_dir)
                    issues_summary_lines.append(f"- {rel_path}: {issue}")

        overall_score = sum(scores) / len(scores) if scores else 0.0
        issues_text = "\n".join(issues_summary_lines) if issues_summary_lines else "No issues found by pylint."

        user_prompt = f"""
Analyze the following Python project located at:
TARGET_DIR: {target_dir}

Overall pylint score (average): {overall_score:.2f}/10

Here are the main issues detected by pylint (file: issue):
{issues_text}

Based on this, produce a prioritized refactoring plan.
"""

        full_prompt = f"{SYSTEM_PROMPT}\n\n{user_prompt}"

        try:
            response = self.llm.invoke(full_prompt)
            text = getattr(response, "content", str(response))

            # Simple extraction: take numbered or bullet lines as plan items
            plan_items: List[str] = []
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped[0].isdigit() or stripped.startswith("- "):
                    plan_items.append(stripped)

            if not plan_items:
                plan_items = [line.strip() for line in text.splitlines() if line.strip()]

            structured = AuditorResponse(
                summary=text,
                files_analyzed=[os.path.relpath(p, target_dir) for p in files],
                refactoring_plan=plan_items,
                overall_score=overall_score,
                critical_issues=len(issues_summary_lines),
            )

            log_experiment(
                agent_name=self.name,
                model_used=self.model_name,
                action=ActionType.ANALYSIS,
                details={
                    "target_directory": target_dir,
                    "input_prompt": full_prompt,
                    "output_response": repr(structured),
                    "files_analyzed": structured.files_analyzed,
                    "issues_found": len(structured.refactoring_plan),
                },
                status="SUCCESS",
            )

            return structured

        except Exception as exc:
            log_experiment(
                agent_name=self.name,
                model_used=self.model_name,
                action=ActionType.ANALYSIS,
                details={
                    "target_directory": target_dir,
                    "input_prompt": full_prompt,
                    "output_response": f"ERROR: {exc}",
                    "error": str(exc),
                },
                status="FAILURE",
            )
            raise
