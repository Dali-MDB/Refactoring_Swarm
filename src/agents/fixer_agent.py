from dataclasses import dataclass
import os
from typing import List, Optional

from src.schemas.agent_responses import FixerResponse
from src.services.file_handler import file_service
from src.services.llm_client import get_llm, get_model_config
from src.utils.logger import log_experiment, ActionType


SYSTEM_PROMPT = """You are an expert Python refactoring engineer.

Your mission:
1. Read the current code and the refactoring plan (and optionally test failure logs).
2. Carefully modify the code to fix bugs and improve quality.
3. Preserve existing behavior unless you are fixing an actual bug.
4. Write the COMPLETE updated file content back.
5. Keep code readable, maintainable, and PEP 8 compliant.
6. When possible, improve testability or add missing tests (if asked in the plan).

Important:
- Never silently delete important logic.
- Prefer small, safe changes when the error context is unclear.

You will be given:
- The path and current content of a Python file.
- A refactoring plan (list of issues / improvements).
- Optional test feedback (pytest failure logs).

Your job: return ONLY the full corrected code for that file.
"""


@dataclass
class FixerAgent:
    """Fixer agent using ChatOpenAI directly (compatible with langchain==0.1.10)."""

    def __post_init__(self) -> None:
        self.name = "Fixer_Agent"
        cfg = get_model_config()
        self.model_name = cfg.get("model") or "mistralai/devstral-2512:free"
        self.llm = get_llm(model_name=self.model_name, temperature=0.2)

    def _extract_code_from_response(self, text: str) -> str:
        """Extract Python code from a markdown-style response."""
        if "```python" in text:
            start = text.index("```python") + len("```python")
            end = text.find("```", start)
            if end != -1:
                return text[start:end].strip()
        if "```" in text:
            start = text.index("```") + len("```")
            end = text.find("```", start)
            if end != -1:
                return text[start:end].strip()
        return text.strip()


    def _fix_single_file(
        self,
        file_path: str,
        target_dir: str,
        refactoring_plan: List[str],
        test_feedback: Optional[str],
    ) -> FixerResponse:
        abs_path = os.path.abspath(file_path)
        code = file_service.read_file_to_text(abs_path)
        if code is None:
            return FixerResponse(
                success=False,
                file_fixed=os.path.relpath(abs_path, target_dir),
                changes_made=[],
                error=f"Could not read file {abs_path}",
            )

        rel_path = os.path.relpath(abs_path, target_dir)
        plan_text = "\n".join(refactoring_plan) if refactoring_plan else "No explicit plan provided."
        feedback_text = test_feedback or "No previous test feedback; this is the first attempt."

        user_prompt = f"""
You are working on the project at: {target_dir}

CRITICAL: Test failures take ABSOLUTE PRIORITY over refactoring improvements.
If tests are failing, you MUST fix those failures first before making any other changes.

Latest test feedback (if any):
{feedback_text}

Refactoring plan (address only AFTER fixing test failures):
{plan_text}

Now fix the following file: {rel_path}

Current content:
```python
{code}
```

Task:
1. FIRST PRIORITY: Fix all bugs that cause test failures. Make sure the code passes all tests.
2. SECOND PRIORITY: Only after tests pass, address refactoring items if they don't conflict with test requirements.
3. Preserve correct behavior and improve code quality where reasonable.

Return ONLY the complete corrected content of this file inside a single Python code block.
"""

        try:
            response = self.llm.invoke(user_prompt)
            text = getattr(response, "content", str(response))
            fixed_code = self._extract_code_from_response(text)
            ok = file_service.write_text_to_file(abs_path, fixed_code)

            changes = ["Updated file based on refactoring plan and test feedback."]

            log_experiment(
                agent_name=self.name,
                model_used=self.model_name,
                action=ActionType.FIX,
                details={
                    "target_directory": target_dir,
                    "file_fixed": rel_path,
                    "input_prompt": user_prompt,
                    "output_response": text,
                    "changes_made": changes,
                    "success": ok,
                },
                status="SUCCESS" if ok else "FAILURE",
            )

            return FixerResponse(
                success=ok,
                file_fixed=rel_path,
                changes_made=changes,
                error=None if ok else "Failed to write updated file to disk.",
            )

        except Exception as exc:
            log_experiment(
                agent_name=self.name,
                model_used=self.model_name,
                action=ActionType.FIX,
                details={
                    "target_directory": target_dir,
                    "file_fixed": rel_path,
                    "input_prompt": user_prompt,
                    "output_response": f"ERROR: {exc}",
                    "error": str(exc),
                },
                status="FAILURE",
            )
            return FixerResponse(
                success=False,
                file_fixed=rel_path,
                changes_made=[],
                error=str(exc),
            )

    def run(
        self,
        target_dir: str,
        sandbox_dir: str,
        refactoring_plan: List[str],
        test_feedback: Optional[str] = None,
    ) -> List[FixerResponse]:
        """
        Apply fixes according to the refactoring plan and optional test feedback.

        For now, we apply fixes to all Python files under target_dir. You can later
        make this smarter by mapping plan items to specific files.
        """
        del sandbox_dir  # unused, kept for API compatibility

        # Find all Python files (excluding test files)
        python_files: List[str] = []
        for root, dirs, files in os.walk(target_dir):
            dirs[:] = [d for d in dirs if d not in ["__pycache__", ".git", "venv", "node_modules"]]
            for file in files:
                if file.endswith(".py") and not file.startswith("test_"):
                    python_files.append(os.path.join(root, file))

        # Apply fixes to each file
        results: List[FixerResponse] = []
        for path in python_files:
            results.append(
                self._fix_single_file(
                    file_path=path,
                    target_dir=target_dir,
                    refactoring_plan=refactoring_plan,
                    test_feedback=test_feedback,
                )
            )
        return results
