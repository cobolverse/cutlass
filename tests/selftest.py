#!/usr/bin/env python3
"""cutlass's own tests.

Every fixture test case's name starts with the outcome it must have
("pass:", "fail:" or "error:"); this script runs the fixtures, reads the JUnit
XML cutlass writes and checks each outcome. Suites in tests/bad/ must be
rejected with exit status 2. examples/payroll.cut must pass on every compiler
in $CUTLASS_COMPILERS (default: gnucobol).

    python3 tests/selftest.py
    CUTLASS_COMPILERS=gnucobol,cobol2rust,ferrobol COBOL2RUST=... FERROBOL=... python3 tests/selftest.py
"""
import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CUTLASS = [sys.executable, str(ROOT / "cutlass.py"), "--no-color"]
sys.path.insert(0, str(ROOT))
import cutlass  # noqa: E402

failures = []


def check(cond, msg):
    print(("ok    " if cond else "FAIL  ") + msg)
    if not cond:
        failures.append(msg)


def run(args):
    return subprocess.run(CUTLASS + args, capture_output=True, text=True, cwd=ROOT)


def outcomes(junit):
    tree = ET.parse(junit)
    res = {}
    for tc in tree.iter("testcase"):
        status = "pass"
        if tc.find("failure") is not None:
            status = "fail"
        elif tc.find("error") is not None:
            status = "error"
        elif tc.find("skipped") is not None:
            status = "skipped"
        res[(tc.get("classname"), tc.get("name"))] = status
    return tree, res


def fixtures():
    for cut in sorted((ROOT / "tests" / "fixtures").glob("*.cut")):
        with tempfile.TemporaryDirectory() as tmp:
            junit = os.path.join(tmp, "junit.xml")
            extra = ["--timeout", "3"] if cut.stem == "hang" else []
            p = run([str(cut), "--junit", junit] + extra)
            if not os.path.exists(junit):
                check(False, f"{cut.name}: no JUnit written\n{p.stdout}{p.stderr}")
                continue
            tree, res = outcomes(junit)
            for (_, name), status in res.items():
                want = name.split(":", 1)[0]
                check(status == want, f"{cut.name}: '{name}' is {status}")
            any_bad = any(s != "pass" for s in res.values())
            check(p.returncode == (1 if any_bad else 0), f"{cut.name}: exit status {p.returncode}")
            root = tree.getroot()
            check(int(root.get("tests")) == len(res), f"{cut.name}: <testsuites tests> counts every case")


def failure_details():
    with tempfile.TemporaryDirectory() as tmp:
        junit = os.path.join(tmp, "junit.xml")
        run(["tests/fixtures/failing.cut", "--junit", junit])
        text = Path(junit).read_text()
        check("actual:   [0043]" in text, "failure shows the actual value")
        check("expected: [0006]" in text, "failure shows an identifier's expected value")
        check('failing.cut:16: EXPECT WS-S TO BE "WORLD"' in text, "failure names file:line and the EXPECT")
        check("about to STOP RUN" in text, "DISPLAY output before a STOP RUN is kept as system-out")
        check(text.count("<failure") == 4, "only failing EXPECTs are reported (4)")


def bad_suites():
    for cut in sorted((ROOT / "tests" / "bad").glob("*.cut")):
        p = run([str(cut)])
        check(p.returncode == 2 and p.stderr.startswith("cutlass: "), f"{cut.name}: rejected ({p.stderr.strip()})")


def layout():
    for cut in sorted((ROOT / "tests" / "fixtures").glob("*.cut")) + [ROOT / "examples" / "payroll.cut"]:
        suite = cutlass.parse_suite(cut)
        prog = cutlass.resolve_program(suite, None)
        text = cutlass.generate(suite, prog)
        fixed = cutlass.detect_format(prog.read_text().splitlines(), "auto").fixed
        if fixed:
            long_lines = [l for l in text.splitlines() if len(l) > 72 and l[6:7] not in ("*",)]
            check(not long_lines, f"{cut.name}: generated fixed-format lines fit column 72")


def lowering():
    E = cutlass.Expect
    cases = {
        "EXPECT A TO BE 1": "IF NOT (A = 1)",
        "EXPECT A NOT TO BE 1": "IF A = 1",
        "EXPECT A TO BE NOT 1": "IF A = 1",
        "EXPECT FLAG TO BE TRUE": "IF NOT FLAG",
        "EXPECT FLAG TO BE FALSE": "IF FLAG",
        "EXPECT FLAG NOT TO BE TRUE": "IF FLAG",
        "EXPECT A TO BE NUMERIC": "IF A IS NOT NUMERIC",
        "EXPECT T(I, 2) TO BE 'X'": "IF NOT (T(I, 2) = 'X')",
        "EXPECT A <> B": "IF NOT (A NOT = B)",
        "EXPECT A > 1 AND B < 2.": "IF NOT (A > 1 AND B < 2)",
        "EXPECT A TO BE \"TO BE\"": "IF NOT (A = \"TO BE\")",
    }
    for text, want in cases.items():
        got = cutlass.lower_expect(E(1, 1, text), "t")[0]
        check(got == want, f"lower: {text!r} -> {got!r}")


def portable():
    comps = os.environ.get("CUTLASS_COMPILERS", "gnucobol")
    for comp in comps.split(","):
        p = run(["examples/payroll.cut", "-c", comp])
        check(p.returncode == 0, f"examples/payroll.cut passes on {comp}")
        if p.returncode:
            print(p.stdout + p.stderr)


lowering()
layout()
bad_suites()
fixtures()
failure_details()
portable()
print(f"\n{len(failures)} self-test failure(s)")
sys.exit(1 if failures else 0)
