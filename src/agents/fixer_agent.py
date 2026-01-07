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
        self.model_name = cfg.get("model") or "meta-llama/llama-3.2-3b-instruct:free"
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

    # ========= TEST GENERATION (only if no tests exist yet) =========

    def _has_tests(self, target_dir: str) -> bool:
        """Return True if there is at least one pytest-style test file in target_dir."""
        for root, dirs, files in os.walk(target_dir):
            dirs[:] = [d for d in dirs if d not in ["__pycache__", ".git", "venv", "node_modules"]]
            for file in files:
                if file.startswith("test_") and file.endswith(".py"):
                    return True
        return False

    def _generate_tests_for_file(
        self,
        file_path: str,
        target_dir: str,
        refactoring_plan: List[str],
    ) -> None:
        """
        Generate a pytest test file for a given Python module.

        This is only called on the very first pass when no tests exist yet.
        """
        code = file_service.read_file_to_text(file_path)
        if code is None:
            return

        rel_path = os.path.relpath(file_path, target_dir)
        module_name = os.path.splitext(os.path.basename(file_path))[0]
        plan_text = "\n".join(refactoring_plan) if refactoring_plan else "No explicit refactoring plan provided."

        user_prompt = f"""
You are an expert Python testing engineer.

Project root: {target_dir}
Target module file: {rel_path}

Here is the current content of the module:
```python
{code}
```

High-level refactoring / quality plan:
{plan_text}

Task:
- Write a pytest test file for this module.
- Cover the main public functions and typical edge cases.
- Use simple, deterministic assertions (no randomness, no external I/O).
- The tests must import from '{module_name}' and be executable with pytest.

Return ONLY the complete content of the pytest test file inside a single Python code block.
"""

        # Use a dedicated prompt for test generation (no need to reuse SYSTEM_PROMPT here)
        try:
            response = self.llm.invoke(user_prompt)
            text = getattr(response, "content", str(response))
            test_code = self._extract_code_from_response(text)

            # Compute test file path (same directory, prefixed with test_)
            test_file_name = f"test_{module_name}.py"
            test_file_path = os.path.join(os.path.dirname(file_path), test_file_name)

            ok = file_service.write_text_to_file(test_file_path, test_code)

            log_experiment(
                agent_name=self.name,
                model_used=self.model_name,
                action=ActionType.GENERATION,
                details={
                    "target_directory": target_dir,
                    "file_generated": os.path.relpath(test_file_path, target_dir),
                    "input_prompt": user_prompt,
                    "output_response": text,
                    "success": ok,
                },
                status="SUCCESS" if ok else "FAILURE",
            )

        except Exception as exc:
            # If test generation fails, we log it but do not block the main fixing loop.
            log_experiment(
                agent_name=self.name,
                model_used=self.model_name,
                action=ActionType.GENERATION,
                details={
                    "target_directory": target_dir,
                    "file_generated": rel_path,
                    "input_prompt": user_prompt,
                    "output_response": f"ERROR: {exc}",
                    "error": str(exc),
                },
                status="FAILURE",
            )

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

Refactoring plan:
{plan_text}

Latest test feedback (if any):
{feedback_text}

Now fix the following file: {rel_path}

Current content:
```python
{code}
```

Task:
- Fix bugs that cause test failures and address the most important refactoring items for this file.
- Preserve correct behavior and improve code quality where reasonable.
- Return ONLY the complete corrected content of this file inside a single Python code block.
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
        del sandbox_dir  # unused for now, API compatibility

        python_files: List[str] = []
        for root, dirs, files in os.walk(target_dir):
            dirs[:] = [d for d in dirs if d not in ["__pycache__", ".git", "venv", "node_modules"]]
            for file in files:
                if file.endswith(".py"):
                    python_files.append(os.path.join(root, file))

        # === One-time test generation: only if NO tests exist yet ===
        if not self._has_tests(target_dir):
            for path in python_files:
                base = os.path.basename(path)
                if base.startswith("test_") or not base.endswith(".py"):
                    continue
                # Don't generate tests for __init__.py
                if base == "__init__.py":
                    continue
                self._generate_tests_for_file(path, target_dir, refactoring_plan)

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
