from dataclasses import dataclass
import os
import subprocess
from typing import Optional

from src.schemas.agent_responses import JudgeResponse
from src.utils.logger import log_experiment, ActionType


@dataclass
class JudgeAgent:
    """Judge agent that runs pytest directly (no LangChain dependency)."""

    def __post_init__(self) -> None:
        self.name = "Judge_Agent"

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

    def run(self, target_dir: str, sandbox_dir: str) -> JudgeResponse:
        """Execute tests and return a structured judgment."""
        del sandbox_dir  # unused for now, kept for API compatibility

        input_prompt = f"Running pytest on project at {target_dir}"

        success, passed, failed, output = self._run_pytest(target_dir)

        all_tests_passed = success
        error_logs: Optional[str] = None

        if not success:
            # Keep only the first ~2000 characters of the output for logging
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
