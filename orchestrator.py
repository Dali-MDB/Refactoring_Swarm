import argparse
import os
import sys

from dotenv import load_dotenv

from src.agents.auditor_agent import AuditorAgent
from src.agents.fixer_agent import FixerAgent
from src.agents.judge_agent import JudgeAgent
from src.utils.logger import log_experiment, ActionType


load_dotenv()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target_dir", type=str, required=True)
    args = parser.parse_args()

    target_dir = os.path.abspath(args.target_dir)
    sandbox_dir = target_dir  # using target_dir as sandbox root

    if not os.path.exists(target_dir):
        print(f"❌ Dossier {target_dir} introuvable.")
        sys.exit(1)

    print(f"🚀 DÉMARRAGE SUR : {target_dir}")

    # Startup log (ActionType.ANALYSIS used with required fields)
    log_experiment(
        agent_name="System",
        model_used="unknown",
        action=ActionType.ANALYSIS,
        details={
            "input_prompt": f"Startup with target_dir={target_dir}",
            "output_response": "System initialized.",
            "target_directory": target_dir,
        },
        status="SUCCESS",
    )

    auditor = AuditorAgent()
    fixer = FixerAgent()
    judge = JudgeAgent()

    # 1) Auditor runs once
    print("\n📋 [AUDITOR] Analyzing codebase...")
    try:
        audit_result = auditor.run(target_dir=target_dir, sandbox_dir=sandbox_dir)
        print(f"✅ Auditor analyzed {len(audit_result.files_analyzed)} files.")
        print(f"✅ Refactoring items: {len(audit_result.refactoring_plan)}")
    except Exception as exc:
        print(f"❌ Auditor failed: {exc}")
        sys.exit(1)

    # Step 2: Create tests if missing, then run initial tests
    print("\n⚖️ [JUDGE] Creating tests (if missing)...")
    try:
        judge.run(
            target_dir=target_dir,
            sandbox_dir=sandbox_dir,
            refactoring_plan=audit_result.refactoring_plan,
            create_tests_if_missing=True,
        )
        print("✅ Tests ready (created or already existed)")
    except Exception as exc:
        print(f"⚠️ Judge test creation warning: {exc}")

    # Step 3: Run initial tests to get feedback for first Fixer iteration
    print("\n⚖️ [JUDGE] Running initial tests...")
    initial_judge_result = None
    try:
        initial_judge_result = judge.run(
            target_dir=target_dir,
            sandbox_dir=sandbox_dir,
            refactoring_plan=None,
            create_tests_if_missing=False,
        )
        if initial_judge_result.all_tests_passed:
            print("✅ All tests passed! No fixes needed.")
            return
        print(f"⚠️ Initial tests failed: {initial_judge_result.tests_failed} failed, {initial_judge_result.tests_passed} passed")
    except Exception as exc:
        print(f"❌ Judge error during initial test run: {exc}")
        sys.exit(1)

    # Step 4: Fixer-Judge feedback loop (max 10 iterations)
    max_iterations = 10
    last_test_feedback = initial_judge_result.error_logs if initial_judge_result and not initial_judge_result.all_tests_passed else None

    for iteration in range(1, max_iterations + 1):
        print(f"\n🔧 [FIXER] Iteration {iteration} – Applying fixes...")
        try:
            fixer_results = fixer.run(
                target_dir=target_dir,
                sandbox_dir=sandbox_dir,
                refactoring_plan=audit_result.refactoring_plan,
                test_feedback=last_test_feedback,
            )
            for fr in fixer_results:
                status_icon = "✅" if fr.success else "❌"
                print(f"{status_icon} Fixed file: {fr.file_fixed} | changes: {len(fr.changes_made)}")
                if not fr.success and fr.error:
                    print(f"   Error: {fr.error}")
        except Exception as exc:
            print(f"❌ Fixer error: {exc}")
            break

        print(f"\n⚖️ [JUDGE] Iteration {iteration} – Running tests...")
        try:
            judge_result = judge.run(
                target_dir=target_dir,
                sandbox_dir=sandbox_dir,
                refactoring_plan=None,
                create_tests_if_missing=False,
            )
        except Exception as exc:
            print(f"❌ Judge error: {exc}")
            break

        if judge_result.all_tests_passed:
            print(f"✅ All tests passed! (passed={judge_result.tests_passed}, failed={judge_result.tests_failed})")
            print("✅ MISSION_COMPLETE")
            return

        # Tests failed → prepare feedback for next Fixer iteration
        print(
            f"❌ Tests failed (passed={judge_result.tests_passed}, "
            f"failed={judge_result.tests_failed}). Preparing feedback for Fixer..."
        )
        if judge_result.error_logs:
            last_test_feedback = judge_result.error_logs[:2000]
        else:
            last_test_feedback = "Tests failed but no detailed error_logs were provided."

    # If we exit the loop without success
    print("\n⚠️ Max iterations reached. Mission not completed successfully.")
    print("❌ MISSION_INCOMPLETE")


if __name__ == "__main__":
    main()
