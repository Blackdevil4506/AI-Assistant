import os
import subprocess
import sys
from pathlib import Path

py_exe = r"C:\Users\Harsh\AppData\Local\Programs\Python\Python314\python.exe"
scratch_dir = Path("scratch")
test_files = sorted([f for f in scratch_dir.glob("test_*.py")])

passed_suites = 0
failed_suites = 0

print(f"Found {len(test_files)} test suites in scratch/")
env = os.environ.copy()
env["PYTHONPATH"] = f"{Path.cwd()};{Path.cwd() / 'jarvis'}"

runner_code = """
import sys, os
cwd = r'{cwd}'
parent = r'{parent}'
if cwd not in sys.path: sys.path.insert(0, cwd)
if parent not in sys.path: sys.path.insert(0, parent)
try:
    import JARVIS as j
    sys.modules['jarvis'] = j
except Exception:
    pass
test_file = r'{test_file}'
import runpy
runpy.run_path(test_file, run_name='__main__')
"""

for f in test_files:
    script = runner_code.format(cwd=Path.cwd(), parent=Path.cwd().parent, test_file=f.resolve())
    res = subprocess.run([py_exe, "-c", script], capture_output=True, text=True, env=env)
    out = res.stdout + res.stderr
    if "OK" in out or res.returncode == 0:
        # Check if skipped or passed
        last_line = out.strip().splitlines()[-1] if out.strip() else ""
        print(f"[PASS] {f.name}: {last_line}")
        passed_suites += 1
    else:
        print(f"[FAIL] {f.name} (exit {res.returncode}):")
        print(out[-400:])
        failed_suites += 1

print("\n" + "="*50)
print(f"Summary: {passed_suites} PASSED, {failed_suites} FAILED out of {len(test_files)}")
print("="*50)
if failed_suites > 0:
    sys.exit(1)
sys.exit(0)
