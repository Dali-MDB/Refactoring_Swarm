from dataclasses import dataclass
import os
import subprocess
from typing import List, Optional

from src.schemas.agent_responses import JudgeResponse
from src.services.file_handler import file_service
from src.services.llm_client import get_llm, get_model_config
from src.utils.logger import log_experiment, ActionType


@dataclass
class JudgeAgent:
    """Judge agent that creates tests (if missing) and runs pytest."""

    def __post_init__(self) -> None:
        self.name = "Judge_Agent"
        cfg = get_model_config()
        self.model_name = cfg.get("model") or "mistralai/devstral-2512:free"
        self.llm = get_llm(model_name=self.model_name, temperature=0.1)

    def _has_tests(self, target_dir: str) -> bool:
        """Return True if there is at least one pytest-style test file in target_dir."""
        for root, dirs, files in os.walk(target_dir):
            dirs[:] = [d for d in dirs if d not in ["__pycache__", ".git", "venv", "node_modules"]]
            for file in files:
                if file.startswith("test_") and file.endswith(".py"):
                    return True
        return False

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

    def _generate_tests_for_file(
        self,
        file_path: str,
        target_dir: str,
        refactoring_plan: List[str],
    ) -> bool:
        """
        Generate a pytest test file for a given Python module.
        Returns True if test file was created successfully.
        """
        code = file_service.read_file_to_text(file_path)
        if code is None:
            return False

        rel_path = os.path.relpath(file_path, target_dir)
        module_name = os.path.splitext(os.path.basename(file_path))[0]
        plan_text = "\n".join(refactoring_plan) if refactoring_plan else "No explicit refactoring plan provided."

        # Determine the directory structure for imports
        module_dir = os.path.dirname(file_path)
        is_same_dir = module_dir == target_dir or os.path.dirname(rel_path) == ""
        
        # Build import statement - use simple direct import if in same directory
        if is_same_dir:
            import_stmt = f"from {module_name} import"
        else:
            # If in subdirectory, use direct import (pytest will handle it)
            import_stmt = f"from {module_name} import"
        
        user_prompt = f"""
You are an expert Python testing engineer.

Project root: {target_dir}
Target module file: {rel_path}
Module name: {module_name}

Here is the current content of the module:
```python
{code}
```

High-level refactoring / quality plan:
{plan_text}

CRITICAL INSTRUCTIONS:
1. Create a pytest test file named `test_{module_name}.py` in the SAME directory as the module file.
2. Use SIMPLE direct imports: `from {module_name} import function1, function2` (NO relative imports like `..` or `from .module`)
3. The test file will be in the same directory as the module, so use: `from {module_name} import ...`
4. Write test functions using pytest: `def test_*():` 
5. Test all public functions/classes in the module.
6. Make sure the code is syntactically correct and can be imported by pytest.
7. Do NOT use relative imports (no `..` or `.` imports).
8. Do NOT assume any parent package structure.

Example import (if module is `home.py`):
```python
from home import main, factorial
```

Return ONLY the complete test file content inside a Python code block (```python ... ```).
"""

        try:
            response = self.llm.invoke(user_prompt)
            text = getattr(response, "content", str(response))
            test_code = self._extract_code_from_response(text)

            # Fix common import issues: replace relative imports with direct imports
            import re
            # Fix: from ..module_name import -> from module_name import
            test_code = re.sub(r'from\s+\.\.+([a-zA-Z_][a-zA-Z0-9_]*)\s+import', r'from \1 import', test_code)
            # Fix: from .module_name import -> from module_name import  
            test_code = re.sub(r'from\s+\.([a-zA-Z_][a-zA-Z0-9_]*)\s+import', r'from \1 import', test_code)
            # Fix: from ..folder2.module_name import -> from module_name import (if module_name matches)
            test_code = re.sub(r'from\s+\.\.[^.]+\.[^.]+\s+import\s+', f'from {module_name} import ', test_code)

            # Determine test file path
            test_file_path = os.path.join(os.path.dirname(file_path), f"test_{module_name}.py")

            # Write test file
            success = file_service.write_text_to_file(test_file_path, test_code)

            log_experiment(
                agent_name=self.name,
                model_used=self.model_name,
                action=ActionType.GENERATION,
                details={
                    "target_directory": target_dir,
                    "module_file": rel_path,
                    "test_file": os.path.relpath(test_file_path, target_dir),
                    "input_prompt": user_prompt,
                    "output_response": text,
                    "test_code_generated": len(test_code),
                },
                status="SUCCESS" if success else "FAILURE",
            )

            return success

        except Exception as exc:
            log_experiment(
                agent_name=self.name,
                model_used=self.model_name,
                action=ActionType.GENERATION,
                details={
                    "target_directory": target_dir,
                    "module_file": rel_path,
                    "input_prompt": user_prompt,
                    "output_response": f"ERROR: {exc}",
                    "error": str(exc),
                },
                status="FAILURE",
            )
            return False

    def _ensure_tests_exist(self, target_dir: str, refactoring_plan: List[str]) -> None:
        """
        Create test files for all Python modules if they don't exist yet.
        This is called ONCE before the first test run.
        """
        if self._has_tests(target_dir):
            return  # Tests already exist, skip generation

        # Find all non-test Python files
        python_files: List[str] = []
        for root, dirs, files in os.walk(target_dir):
            dirs[:] = [d for d in dirs if d not in ["__pycache__", ".git", "venv", "node_modules"]]
            for file in files:
                if file.endswith(".py") and not file.startswith("test_") and file != "__init__.py":
                    python_files.append(os.path.join(root, file))

        # Generate tests for each module
        for file_path in python_files:
            self._generate_tests_for_file(file_path, target_dir, refactoring_plan)

    def _run_pytest(self, target_dir: str) -> tuple[bool, int, int, str]:
        """Run pytest in target_dir and return (success, passed, failed, output)."""
        try:
            result = subprocess.run(
                ["pytest", target_dir, "-v", "--tb=short"],
                capture_output=True,
                text=True,
                timeout=60,
            )
            output = result.stdout + result.stderr
            success = result.returncode == 0

            passed = output.count("PASSED")
            failed = output.count("FAILED")

            return success, passed, failed, output
        except subprocess.TimeoutExpired:
            return False, 0, 0, "Error: Tests timed out after 60 seconds"
        except FileNotFoundError:
            return False, 0, 0, "Error: pytest not found. Make sure pytest is installed."
        except Exception as exc:  # pragma: no cover - defensive
            return False, 0, 0, f"Error running tests: {exc}"

    def run(
        self,
        target_dir: str,
        sandbox_dir: str,
        refactoring_plan: Optional[List[str]] = None,
        create_tests_if_missing: bool = True,
    ) -> JudgeResponse:
        """
        Execute tests and return a structured judgment.
        
        Args:
            target_dir: Directory containing code to test
            sandbox_dir: Sandbox directory (unused, kept for API compatibility)
            refactoring_plan: Refactoring plan from Auditor (used for test generation context)
            create_tests_if_missing: If True, create test files if they don't exist (first time only)
        """
        del sandbox_dir  # unused for now, kept for API compatibility

        # Create tests if they don't exist (only first time)
        if create_tests_if_missing and refactoring_plan:
            self._ensure_tests_exist(target_dir, refactoring_plan)

        input_prompt = f"Running pytest on project at {target_dir}"

        success, passed, failed, output = self._run_pytest(target_dir)
        all_tests_passed = success
        error_logs: Optional[str] = None

        if not success:
            error_logs = output[:2000]

        response = JudgeResponse(
            all_tests_passed=all_tests_passed,
            tests_passed=passed,
            tests_failed=failed,
            error_logs=error_logs,
            quality_score=None,
        )

        action = ActionType.ANALYSIS if all_tests_passed else ActionType.DEBUG

        log_experiment(
            agent_name=self.name,
            model_used="pytest",
            action=action,
            details={
                "target_directory": target_dir,
                "input_prompt": input_prompt,
                "output_response": output[:1000],
                "all_tests_passed": all_tests_passed,
                "tests_passed": passed,
                "tests_failed": failed,
                "error_logs": (error_logs or "")[:1000],
            },
            status="SUCCESS" if all_tests_passed else "FAILURE",
        )

        return response
