#!/usr/bin/env python3
"""Build cutlass's GitHub Pages site into build/site.

Nothing on the results parts of the page is typed by hand: this script runs
cutlass on the example suites and on a deliberately failing fixture, asks it
for the merged program (--emit), reads the JUnit XML it wrote, and pastes the
real output into site/index.html. If the examples stop passing on GnuCOBOL,
the build fails rather than publish a page that lies.

    python3 site/build.py                         # GnuCOBOL only
    CUTLASS_COMPILERS=gnucobol,cobol2rust,ferrobol \
      COBOL2RUST=../cobol2rust/cobol2rust.py FERROBOL=../ferrobol/target/release/ferrobol \
      python3 site/build.py --out build/site

Python 3.8+, standard library only (like cutlass itself).
"""

from __future__ import annotations

import argparse
import difflib
import html
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Tuple

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
CUTLASS = ROOT / "cutlass.py"

# --------------------------------------------------------------------------
# Running cutlass
# --------------------------------------------------------------------------


def run_cutlass(args: List[str], ok_codes=(0,)) -> str:
    cmd = [sys.executable, str(CUTLASS), "--no-color", *args]
    p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if p.returncode not in ok_codes:
        sys.exit(f"site/build.py: `cutlass {' '.join(args)}` exited {p.returncode}, "
                 f"expected {ok_codes}:\n{p.stdout}{p.stderr}")
    return p.stdout


def compiler_args(compilers: List[str]) -> List[str]:
    out = ["-c", ",".join(compilers)]
    if os.environ.get("COBOL2RUST"):
        out += ["--cobol2rust", os.environ["COBOL2RUST"]]
    if os.environ.get("FERROBOL"):
        out += ["--ferrobol", os.environ["FERROBOL"]]
    return out


def tool_version(cmd: List[str]) -> str:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        return (p.stdout or p.stderr).strip().splitlines()[0]
    except (OSError, IndexError, subprocess.TimeoutExpired):
        return ""


def git_short(path: str) -> str:
    """The commit of a checkout that holds `path`, or ''."""
    if not path:
        return ""
    d = Path(path).resolve()
    d = d if d.is_dir() else d.parent
    try:
        p = subprocess.run(["git", "-C", str(d), "rev-parse", "--short=12", "HEAD"],
                           capture_output=True, text=True, timeout=30)
        return p.stdout.strip() if p.returncode == 0 else ""
    except OSError:
        return ""


# --------------------------------------------------------------------------
# Highlighting (tiny, on purpose: COBOL is mostly words)
# --------------------------------------------------------------------------

CUT_WORDS = {
    "TESTSUITE", "TESTCASE", "EXPECT", "MOCK", "END-MOCK", "BEFORE-EACH", "AFTER-EACH",
    "PROGRAM", "TO", "BE", "EQUAL", "NOT",
}
COBOL_WORDS = set("""
IDENTIFICATION DIVISION PROGRAM-ID DATA WORKING-STORAGE LINKAGE SECTION PROCEDURE
PIC VALUE VALUES MOVE IF ELSE END-IF PERFORM COMPUTE DISPLAY STOP RUN GOBACK EXIT PARAGRAPH
CONTINUE UNTIL END-PERFORM AND OR NOT TO OF IN TRUE FALSE ZERO ZEROS SPACE SPACES
USING CALL EVALUATE WHEN END-EVALUATE ADD SUBTRACT MULTIPLY DIVIDE GIVING NUMERIC
ALPHABETIC POSITIVE NEGATIVE COPY
""".split())
TOKEN = re.compile(r'("[^"]*"?|\'[^\']*\'?)|([0-9]+\.[0-9]+(?![A-Za-z-])|[A-Za-z0-9][A-Za-z0-9-]*)|(\s+)|(.)')


def hl_words(text: str, cut: bool) -> str:
    out = []
    for m in TOKEN.finditer(text):
        s, w, sp, other = m.groups()
        if s is not None:
            out.append(f'<span class="s">{html.escape(s)}</span>')
        elif w is not None:
            up = w.upper()
            if cut and up in CUT_WORDS and up not in ("TO", "BE", "NOT", "EQUAL"):
                out.append(f'<span class="ck">{html.escape(w)}</span>')
            elif up in COBOL_WORDS or (cut and up in CUT_WORDS):
                out.append(f'<span class="k">{html.escape(w)}</span>')
            elif re.fullmatch(r"[0-9]+(\.[0-9]+)?", w):
                out.append(f'<span class="n">{html.escape(w)}</span>')
            else:
                out.append(html.escape(w))
        else:
            out.append(html.escape(sp if sp is not None else other))
    return "".join(out)


def hl_line(line: str, cut: bool = False) -> str:
    """One fixed-format line: columns 1-6 sequence, 7 indicator, then code."""
    if "*>" in line and '"' not in line.split("*>")[0]:
        code, _, comment = line.partition("*>")
        return hl_words(code, cut) + f'<span class="c">*&gt;{html.escape(comment)}</span>'
    if len(line) >= 7 and line[6] in "*/":
        return f'<span class="c">{html.escape(line)}</span>'
    return hl_words(line, cut)


def code_block(text: str, cut: bool = False, marks: Dict[int, str] = None) -> str:
    rows = []
    for i, line in enumerate(text.rstrip("\n").split("\n"), 1):
        cls = (marks or {}).get(i, "")
        rows.append(f'<span class="ln {cls}" data-n="{i}">{hl_line(line, cut) or " "}</span>')
    ruler = "".join("+" if i % 10 == 5 else str(i // 10 % 10) if i % 10 == 0 else "-" for i in range(1, 73))
    head = f'<span class="ln ruler" aria-hidden="true">{ruler}</span>'
    return '<pre class="cobol"><code>' + head + "".join(rows) + "</code></pre>"


def console_block(text: str, prompt: str) -> str:
    rows = [f'<span class="ln prompt">$ {html.escape(prompt)}</span>']
    for line in text.rstrip("\n").split("\n"):
        e = html.escape(line)
        e = re.sub(r"^(\s+)PASS\b", r'\1<b class="pass">PASS</b>', e)
        e = re.sub(r"^(\s+)FAIL\b", r'\1<b class="fail">FAIL</b>', e)
        e = re.sub(r"^(\s+)ERROR\b", r'\1<b class="err">ERROR</b>', e)
        e = re.sub(r"^(\s+)(actual:)", r'\1<span class="act">\2</span>', e)
        e = re.sub(r"^(\s+)(expected:)", r'\1<span class="exp">\2</span>', e)
        if re.match(r"^\d+ tests?:", line):
            e = f'<span class="total">{e}</span>'
        rows.append(f'<span class="ln">{e or " "}</span>')
    return '<pre class="console"><code>' + "".join(rows) + "</code></pre>"


# --------------------------------------------------------------------------
# The compiler matrix, from JUnit XML
# --------------------------------------------------------------------------


def matrix(junit: Path, compilers: List[str]) -> Tuple[str, Dict[str, Tuple[int, int]]]:
    tree = ET.parse(junit)
    # (suite, case) -> compiler -> (state, message)
    cells: Dict[Tuple[str, str], Dict[str, Tuple[str, str]]] = {}
    order: List[Tuple[str, str]] = []
    totals = {c: [0, 0] for c in compilers}
    for ts in tree.getroot().iter("testsuite"):
        m = re.fullmatch(r"(.*) \[(\S+)\]", ts.get("name", ""))
        suite, comp = (m.group(1), m.group(2)) if m else (ts.get("name"), compilers[0])
        for tc in ts.iter("testcase"):
            key = (suite, tc.get("name"))
            if key not in cells:
                cells[key] = {}
                order.append(key)
            bad = tc.find("failure")
            if bad is None:
                bad = tc.find("error")
            if bad is None:
                state, msg = "pass", "passed"
            else:
                state = "fail" if bad.tag == "failure" else "err"
                detail = (bad.text or "").strip().splitlines()
                msg = " / ".join(x.strip() for x in detail[:2]) or bad.get("message", "")
            cells[key][comp] = (state, msg)
            totals.setdefault(comp, [0, 0])
            totals[comp][1] += 1
            totals[comp][0] += state == "pass"

    label = {"pass": "pass", "fail": "fail", "err": "error"}
    head = "".join(f"<th scope=\"col\">{html.escape(c)}</th>" for c in compilers)
    body, last_suite = [], None
    for suite, case in order:
        if suite != last_suite:
            body.append(f'<tr class="suite"><th colspan="{len(compilers) + 1}" scope="rowgroup">'
                        f"{html.escape(suite)}</th></tr>")
            last_suite = suite
        tds = []
        for c in compilers:
            state, msg = cells[(suite, case)].get(c, ("none", "not run"))
            tds.append(f'<td class="{state}" title="{html.escape(msg, quote=True)}">'
                       f'<span class="dot" aria-hidden="true"></span>{label.get(state, "—")}</td>')
        body.append(f'<tr><th scope="row">{html.escape(case)}</th>{"".join(tds)}</tr>')
    foot = "".join(f"<td>{totals[c][0]}/{totals[c][1]}</td>" for c in compilers)
    table = (f'<div class="matrix-wrap"><table class="matrix"><thead><tr><th scope="col">test case</th>{head}</tr></thead>'
             f'<tbody>{"".join(body)}</tbody><tfoot><tr><th scope="row">passed</th>{foot}</tr></tfoot></table></div>')
    notes = []
    for (suite, case), per in cells.items():
        for c, (state, msg) in per.items():
            if state != "pass":
                notes.append((c, suite, msg))
    seen, lines = set(), []
    for c, suite, msg in notes:
        if (c, suite) in seen:
            continue
        seen.add((c, suite))
        lines.append(f"<li><b>{html.escape(c)}</b> on <i>{html.escape(suite)}</i>: "
                     f"<code>{html.escape(msg)}</code></li>")
    if lines:
        table += '<ul class="matrix-notes">' + "".join(lines) + "</ul>"
    return table, {c: tuple(v) for c, v in totals.items()}


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------


def main() -> int:
    ap = argparse.ArgumentParser(description="Build cutlass's GitHub Pages site.")
    ap.add_argument("--out", default="build/site", help="output directory (default build/site)")
    a = ap.parse_args()
    out = (ROOT / a.out).resolve()
    work = ROOT / "build" / "site-work"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)

    compilers = [c for c in os.environ.get("CUTLASS_COMPILERS", "gnucobol").split(",") if c]

    # The hero run: the plain example suite on GnuCOBOL. It must pass.
    hero = run_cutlass(["examples/payroll.cut"])
    # A run that fails on purpose, to show what a failure looks like.
    failing = run_cutlass(["tests/fixtures/failing.cut"], ok_codes=(1,))
    # The merged program cutlass actually compiles.
    merged = run_cutlass(["examples/payroll.cut", "--emit"])
    # Every example on every compiler, for the matrix. Errors are reported, not fatal:
    # the matrix is where a compiler's gaps show up (ferrobol has no EXIT PARAGRAPH yet).
    junit = work / "junit.xml"
    run_cutlass(["examples", *compiler_args(compilers), "--junit", str(junit)], ok_codes=(0, 1))
    table, totals = matrix(junit, compilers)
    if totals.get("gnucobol", (1, 1))[0] != totals.get("gnucobol", (1, 1))[1]:
        sys.exit("site/build.py: the examples fail on GnuCOBOL; fix that before publishing")

    program = (ROOT / "examples/payroll.cbl").read_text()
    suite = (ROOT / "examples/payroll.cut").read_text()
    mocks = (ROOT / "examples/payroll-mocks.cut").read_text()

    # Mark which lines of the merged program cutlass wrote.
    orig_lines = program.rstrip("\n").split("\n")
    merged_lines = merged.rstrip("\n").split("\n")
    marks: Dict[int, str] = {}
    sm = difflib.SequenceMatcher(a=orig_lines, b=merged_lines, autojunk=False)
    for tag, _i1, _i2, j1, j2 in sm.get_opcodes():
        if tag in ("insert", "replace"):
            for j in range(j1, j2):
                marks[j + 1] = "gen"
    added = len(marks)

    versions = []
    v = tool_version([os.environ.get("COBC", "cobc"), "--version"])
    if v:
        versions.append(v)
    for name, env in (("cobol2rust", "COBOL2RUST"), ("ferrobol", "FERROBOL")):
        if name in compilers and git_short(os.environ.get(env, "")):
            versions.append(f"{name} @ {git_short(os.environ[env])}")
    rustc = tool_version(["rustc", "--version"]) if "cobol2rust" in compilers else ""
    if rustc:
        versions.append(rustc)

    sha = os.environ.get("GITHUB_SHA") or git_short(str(ROOT))
    repo = os.environ.get("GITHUB_REPOSITORY", "cobolverse/cutlass")
    version = re.search(r'__version__ = "([^"]+)"', CUTLASS.read_text()).group(1)
    built = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    hero_tests = re.search(r"^(\d+) tests?:", hero, re.M).group(1)
    all_pass = sum(t[0] for t in totals.values())
    all_runs = sum(t[1] for t in totals.values())

    subs = {
        "VERSION": version,
        "REPO": repo,
        "SHA": sha[:12],
        "BUILT": built,
        "HERO_CONSOLE": console_block(hero, "python3 cutlass.py examples/payroll.cut"),
        "HERO_TESTS": hero_tests,
        "PROGRAM": code_block(program),
        "SUITE": code_block(suite, cut=True),
        "MOCKS": code_block(mocks, cut=True),
        "MERGED": code_block(merged, marks=marks),
        "MERGED_ADDED": str(added),
        "MERGED_TOTAL": str(len(merged_lines)),
        "PROGRAM_TOTAL": str(len(orig_lines)),
        "FAILING_CONSOLE": console_block(failing, "python3 cutlass.py tests/fixtures/failing.cut"),
        "MATRIX": table,
        "MATRIX_COMPILERS": str(len(compilers)),
        "MATRIX_PASS": str(all_pass),
        "MATRIX_RUNS": str(all_runs),
        "VERSIONS": html.escape("; ".join(versions)) or "GnuCOBOL",
    }
    page = (SITE / "index.html").read_text()
    for k, val in subs.items():
        page = page.replace("{{" + k + "}}", val)
    left = re.findall(r"\{\{[A-Z_]+\}\}", page)
    if left:
        sys.exit(f"site/build.py: unfilled placeholders in site/index.html: {sorted(set(left))}")

    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    (out / "index.html").write_text(page)
    for f in ("style.css", "site.js", "favicon.svg"):
        shutil.copy(SITE / f, out / f)
    shutil.copy(CUTLASS, out / "cutlass.py")  # the curl one-liner on the page fetches this
    shutil.copy(junit, out / "junit.xml")
    (out / ".nojekyll").write_text("")
    print(f"site: {out} ({hero_tests} hero tests; matrix {all_pass}/{all_runs} on {', '.join(compilers)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
