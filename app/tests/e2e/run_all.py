#!/home/vermont/Wan2GP/.venv/bin/python -I
"""Run the click-through E2E tests, several at once, and print one PASS/FAIL line per test.

    /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/run_all.py            # every test, 4 at a time
    /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/run_all.py -j 1       # one at a time (the old way)
    /home/vermont/Wan2GP/.venv/bin/python -I tests/e2e/run_all.py stepper animate   # only tests whose name matches

Each test starts its own studio + fake services on its own free ports (never 8090/8091), drives the page
with the system Chrome, stops only the processes it started, and exits 0 only when every step passed and
the page logged no JS/console errors. So tests are independent and run in parallel; each one's output goes to
/tmp/e2e-logs/<test>.log, and a failing test's FAIL lines are printed in the summary.
"""
import argparse
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

E2E = Path(__file__).resolve().parent
PY = "/home/vermont/Wan2GP/.venv/bin/python"
LOGS = Path("/tmp/e2e-logs")
TESTS = ["test_tabs.py", "test_stepper.py", "test_preview.py", "test_image.py", "test_music.py",
         "test_voice.py", "test_chat.py", "test_video.py", "test_objects.py", "test_characters.py",
         "test_wizard.py", "test_animate.py", "test_jobs.py", "test_library.py", "test_scenes.py",
         "test_text_scan.py", "test_upload.py", "test_turn.py", "test_drafts.py"]
# the longest first, so the parallel run ends sooner (measured seconds, rough)
SLOW_FIRST = ["test_stepper.py", "test_animate.py", "test_characters.py", "test_upload.py", "test_drafts.py",
              "test_turn.py", "test_voice.py", "test_wizard.py", "test_preview.py", "test_tabs.py"]


def run_one(name):
    started = time.time()
    log = LOGS / f"{Path(name).stem}.log"
    with open(log, "w") as out:
        answer = subprocess.run([PY, "-I", str(E2E / name)], cwd=str(E2E.parents[1]), stdout=out, stderr=subprocess.STDOUT)
    seconds = round(time.time() - started)
    print(f"{'PASS' if answer.returncode == 0 else 'FAIL'}  {name}  ({seconds} s)", flush=True)
    return name, answer.returncode == 0, seconds, log


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-j", "--jobs", type=int, default=4, help="tests at once (default 4)")
    parser.add_argument("only", nargs="*", help="run only tests whose file name contains one of these")
    args = parser.parse_args()
    names = [name for name in TESTS if not args.only or any(word in name for word in args.only)]
    if not names:
        sys.exit(f"no test matches {args.only}")
    names = sorted(names, key=lambda name: SLOW_FIRST.index(name) if name in SLOW_FIRST else len(SLOW_FIRST))
    present = [name for name in names if (E2E / name).exists()]
    LOGS.mkdir(exist_ok=True)
    started = time.time()
    print(f"running {len(present)} tests, {args.jobs} at a time; logs in {LOGS}/", flush=True)
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        results = list(pool.map(run_one, present))
    print("\n======== e2e summary ========")
    for name, ok, seconds, log in sorted(results, key=lambda item: TESTS.index(item[0])):
        print(f"{'PASS' if ok else 'FAIL'}  {name}  ({seconds} s)")
        if not ok:
            for line in log.read_text(errors="replace").splitlines():
                if line.startswith("FAIL") or line.lstrip().startswith(("AssertionError", "TimeoutError", "Error")):
                    print(f"      {line.strip()[:200]}")
            print(f"      log: {log}")
    print(f"======== {sum(1 for _, ok, _, _ in results if ok)}/{len(results)} tests passed "
          f"in {round(time.time() - started)} s ========")
    return 0 if all(ok for _, ok, _, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
