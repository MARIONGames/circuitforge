"""Run every test class as its own process, a few at a time. Usage: python run_tests.py [name filter]"""
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
SLOWEST = ("Synthesis", "Transistors", "Routing", "Layout", "KicadSymbols", "SecondOpinion", "WholeChip")  # start these first


def classes():
    for name in sorted(os.listdir(HERE)):
        if name.startswith("test_") and name.endswith(".py"):
            with open(os.path.join(HERE, name), encoding="utf-8") as handle:
                text = handle.read()
            for match in re.finditer(r"^class (\w+)\(.*?\):\n((?:[ \t].*\n|\n)*)", text, re.M):
                if "def test_" in match.group(2):
                    yield "%s.%s" % (name[:-3], match.group(1))


def run(target):
    start = time.time()
    done = subprocess.run([sys.executable, "-B", "-m", "unittest", target], cwd=HERE, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    return target, done.returncode, done.stdout, time.time() - start


def main():
    wanted = [c for c in classes() if len(sys.argv) < 2 or sys.argv[1].lower() in c.lower()]
    wanted.sort(key=lambda c: c.split(".")[1] not in SLOWEST)
    failed = skipped = total = 0
    start = time.time()
    with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 1)) as pool:
        for target, code, output, took in pool.map(run, wanted):
            count = int((re.search(r"Ran (\d+) test", output) or [0, 0])[1])
            skips = int((re.search(r"skipped=(\d+)", output) or [0, 0])[1])
            total, skipped = total + count, skipped + skips
            print("%-4s %-34s %2d tests %5.1fs%s" % ("FAIL" if code else "ok", target, count, took,
                                                    "  (%d skipped)" % skips if skips else ""), flush=True)
            if code:
                failed += 1
                print(output)
    print("%d tests in %.0fs, %d skipped, %d groups failed" % (total, time.time() - start, skipped, failed))
    return 1 if failed or not total else 0


if __name__ == "__main__":
    sys.exit(main())
