#!/usr/bin/env python3
"""cutlass: COBOL Unit Tests, Lightly Assembled, Shell-Scripted.

Unit tests for COBOL, written in COBOL. A test suite (``NAME.cut``) holds test
cases made of ordinary COBOL statements plus ``EXPECT`` lines. cutlass merges
the suite into the program under test (so tests can MOVE to its
WORKING-STORAGE and PERFORM its paragraphs), compiles the result with a COBOL
compiler, runs it, and reports per test case on the console and as JUnit XML.

The merged program uses no CALL, no intrinsic functions and no compiler
extensions, so it runs on GnuCOBOL, gcobol, cobol2rust and ferrobol alike.

Single file, Python 3.8+, no dependencies.  ``cutlass --help`` for usage.
"""

from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

__version__ = "0.1.0"

MARK = "##CUT:"


class CutError(Exception):
    """A problem with a suite or program, reported as file:line: message."""


# --------------------------------------------------------------------------
# Suite model and .cut parser
# --------------------------------------------------------------------------


@dataclass
class Expect:
    eid: int
    line: int
    text: str  # the EXPECT line as written


@dataclass
class Mock:
    mid: int
    kind: str  # PARAGRAPH or SECTION
    name: str
    line: int
    body: List[Tuple[int, str]] = field(default_factory=list)
    case: Optional[int] = None  # None: every test case


@dataclass
class Case:
    num: int
    name: str
    line: int
    body: List[Tuple[int, str]] = field(default_factory=list)


@dataclass
class Suite:
    path: Path
    name: str = ""
    program: Optional[str] = None
    program_line: int = 0
    storage: List[Tuple[int, str]] = field(default_factory=list)
    before: List[Tuple[int, str]] = field(default_factory=list)
    after: List[Tuple[int, str]] = field(default_factory=list)
    cases: List[Case] = field(default_factory=list)
    mocks: List[Mock] = field(default_factory=list)
    expects: Dict[int, Expect] = field(default_factory=dict)


def strip_comment(s: str) -> str:
    """Drop a ``*>`` comment that is not inside a literal."""
    quote = None
    for i, c in enumerate(s):
        if quote:
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif s.startswith("*>", i):
            return s[:i]
    return s


def unquote(tok: str) -> str:
    if len(tok) >= 2 and tok[0] == tok[-1] and tok[0] in "\"'":
        return tok[1:-1].replace(tok[0] * 2, tok[0])
    return tok


_KEYWORD = re.compile(
    r"^(TESTSUITE|TESTCASE|PROGRAM|WORKING-STORAGE|BEFORE[- ]EACH|AFTER[- ]EACH|END-BEFORE|END-AFTER"
    r"|MOCK|END-MOCK)(?![\w-])(.*)$",
    re.IGNORECASE,
)


def parse_suite(path: Path) -> Suite:
    suite = Suite(path=path)
    where = None  # list currently receiving body lines
    mock: Optional[Mock] = None
    eid = 0
    text = path.read_text(encoding="utf-8", errors="replace")
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = strip_comment(raw.rstrip("\r\n")).strip()
        if not line or line.startswith("*"):
            continue
        m = _KEYWORD.match(line)
        kw = re.sub(r"\s+", "-", m.group(1).upper()) if m else None
        arg = m.group(2).strip().rstrip(".").strip() if m else ""

        def need_name() -> str:
            if not (len(arg) >= 2 and arg[0] in "\"'" and arg[-1] == arg[0]):
                raise CutError(f"{path}:{lineno}: {kw} needs a quoted name, e.g. {kw} \"adds two numbers\"")
            return unquote(arg)

        if mock is not None and kw not in (None, "END-MOCK"):
            raise CutError(f"{path}:{lineno}: {kw} inside MOCK {mock.name}: close the mock with END-MOCK first")
        if kw == "TESTSUITE":
            suite.name = need_name()
            where = None
        elif kw == "PROGRAM":
            suite.program = need_name()
            suite.program_line = lineno
            where = None
        elif kw == "WORKING-STORAGE":
            where = suite.storage
        elif kw == "BEFORE-EACH":
            where = suite.before
        elif kw == "AFTER-EACH":
            where = suite.after
        elif kw in ("END-BEFORE", "END-AFTER"):  # COBOL Check spelling; blocks end by themselves here
            where = None
        elif kw == "TESTCASE":
            case = Case(num=len(suite.cases) + 1, name=need_name(), line=lineno)
            suite.cases.append(case)
            where = case.body
        elif kw == "MOCK":
            parts = arg.split()
            if len(parts) == 1:
                parts = ["PARAGRAPH"] + parts
            if len(parts) != 2 or parts[0].upper() not in ("PARAGRAPH", "SECTION"):
                raise CutError(f"{path}:{lineno}: write MOCK PARAGRAPH name or MOCK SECTION name")
            in_case = where is not None and suite.cases and where is suite.cases[-1].body
            mock = Mock(
                mid=len(suite.mocks) + 1,
                kind=parts[0].upper(),
                name=parts[1].upper(),
                line=lineno,
                case=suite.cases[-1].num if in_case else None,
            )
            suite.mocks.append(mock)
        elif kw == "END-MOCK":
            if mock is None:
                raise CutError(f"{path}:{lineno}: END-MOCK without MOCK")
            mock = None
        else:
            target = mock.body if mock is not None else where
            if target is None:
                raise CutError(
                    f"{path}:{lineno}: statement outside a block; put it under TESTCASE, "
                    "BEFORE-EACH, AFTER-EACH, WORKING-STORAGE or MOCK"
                )
            if re.match(r"EXPECT\b", line, re.IGNORECASE):
                if target is suite.storage:
                    raise CutError(f"{path}:{lineno}: EXPECT in WORKING-STORAGE")
                eid += 1
                suite.expects[eid] = Expect(eid=eid, line=lineno, text=line.rstrip("."))
                target.append((lineno, f"\0EXPECT {eid}"))
            else:
                target.append((lineno, line))
    if mock is not None:
        raise CutError(f"{path}:{mock.line}: MOCK {mock.name} has no END-MOCK")
    if not suite.name:
        suite.name = path.stem
    return suite


# --------------------------------------------------------------------------
# EXPECT lowering
# --------------------------------------------------------------------------


def tokenize(s: str) -> List[str]:
    """Split on blanks outside literals; keep parentheses attached."""
    toks, cur, quote = [], "", None
    for c in s:
        if quote:
            cur += c
            if c == quote:
                quote = None
        elif c in "\"'":
            cur += c
            quote = c
        elif c.isspace():
            if cur:
                toks.append(cur)
            cur = ""
        else:
            cur += c
    if cur:
        toks.append(cur)
    return toks


def depth_after(tok: str, depth: int) -> int:
    if tok[:1] in "\"'":
        return depth
    return depth + tok.count("(") - tok.count(")")


_RELOPS = {"=", ">", "<", ">=", "<=", "<>"}
_CLASSES = {"NUMERIC", "ALPHABETIC", "ALPHABETIC-LOWER", "ALPHABETIC-UPPER", "POSITIVE", "NEGATIVE"}


_FIGURATIVE = {"ZERO", "ZEROS", "ZEROES", "SPACE", "SPACES", "HIGH-VALUE", "HIGH-VALUES",
               "LOW-VALUE", "LOW-VALUES", "QUOTE", "QUOTES", "NULL", "NULLS"}


def is_literal(text: str) -> bool:
    """A literal's value is already in the EXPECT text; only identifiers are worth DISPLAYing."""
    t = text.strip().upper()
    return (t[:1] in "\"'" or re.fullmatch(r"[+-]?(\d+\.?\d*|\.\d+)", t) is not None
            or t in _FIGURATIVE or t.startswith("ALL "))


def lower_expect(exp: Expect, src: str) -> List[str]:
    """Turn one EXPECT into COBOL statements (no periods)."""
    toks = tokenize(exp.text)[1:]  # drop EXPECT
    if toks and toks[-1].endswith(".") and toks[-1][:1] not in "\"'":
        toks[-1] = toks[-1][:-1]
        if not toks[-1]:
            toks.pop()
    if not toks:
        raise CutError(f"{src}:{exp.line}: empty EXPECT")
    up = [t.upper() for t in toks]
    fail = f'   DISPLAY "{MARK}FAIL:{exp.eid:04d}"'

    # find TO BE / NOT TO BE / TO NOT BE / TO EQUAL at depth 0
    depth, split = 0, None
    for i, t in enumerate(up):
        if depth == 0:
            if t == "TO" and i + 1 < len(up) and up[i + 1] in ("BE", "EQUAL"):
                split = (i, i + 2, False)
                if i + 2 < len(up) and up[i + 1] == "BE" and up[i + 2] == "NOT":
                    split = (i, i + 3, True)
                break
            if t == "NOT" and i + 2 < len(up) and up[i + 1] == "TO" and up[i + 2] in ("BE", "EQUAL"):
                split = (i, i + 3, True)
                break
        depth = depth_after(t, depth)

    def show(label: str, item: str) -> str:
        return f'   DISPLAY "{MARK}{label}:[" {item} "]"'

    if split:
        lhs, rhs, negate = " ".join(toks[: split[0]]), toks[split[1]:], split[2]
        if not lhs or not rhs:
            raise CutError(f"{src}:{exp.line}: EXPECT needs something on both sides of TO BE")
        r = " ".join(rhs)
        ru = r.upper()
        if ru in ("TRUE", "FALSE"):
            want = (ru == "TRUE") != negate
            return [f"IF {'NOT ' if want else ''}{lhs}", fail, "END-IF"]
        if ru in _CLASSES:
            return [f"IF {lhs} IS {'' if negate else 'NOT '}{ru}", fail, show("ACT", lhs), "END-IF"]
        if negate:
            return [f"IF {lhs} = {r}", fail, show("ACT", lhs), "END-IF"]
        lines = [f"IF NOT ({lhs} = {r})", fail, show("ACT", lhs)]
        if not is_literal(r):
            lines.append(show("EXP", r))
        return lines + ["END-IF"]

    # a plain condition; one comparison gets its operands shown on failure
    cond = [("NOT =" if t == "<>" else t) for t in toks]
    depth, ops = 0, []
    for i, t in enumerate(up):
        if depth == 0 and (t in _RELOPS or t in ("AND", "OR")):
            ops.append(i)
        depth = depth_after(t, depth)
    lines = [f"IF NOT ({' '.join(cond)})", fail]
    if len(ops) == 1 and up[ops[0]] in _RELOPS and 0 < ops[0] < len(toks) - 1:
        lhs, rhs = " ".join(toks[: ops[0]]), " ".join(toks[ops[0] + 1:])
        if not is_literal(lhs):
            lines.append(show("ACT", lhs))
        if not is_literal(rhs):
            lines.append(show("EXP", rhs))
    lines.append("END-IF")
    return lines


# --------------------------------------------------------------------------
# Source format handling
# --------------------------------------------------------------------------


class Format:
    def __init__(self, fixed: bool):
        self.fixed = fixed

    def code(self, line: str) -> str:
        """The part of a source line that holds code ("" for comments)."""
        if self.fixed:
            if len(line) > 6 and line[6] in "*/":
                return ""
            if len(line) > 6 and line[6] in "Dd":
                return ""
            return strip_comment(line[7:72])
        s = line.strip()
        if s.startswith("*>") or s.startswith(">>"):
            return ""
        return strip_comment(line)

    def emit(self, text: str, area_a: bool = False, src: str = "") -> List[str]:
        """Lay out generated code, wrapping between tokens to fit column 72."""
        lead = min(len(text) - len(text.lstrip(" ")), 12)
        indent = " " * (7 if area_a else 11 + lead)
        width = 72 - len(indent)
        toks = tokenize(text)
        out, cur = [], ""
        for t in toks:
            if len(t) > width:
                raise CutError(f"{src}: '{t[:40]}...' is longer than {width} characters; shorten it")
            if cur and len(cur) + 1 + len(t) > width:
                out.append(indent + cur)
                cur = t
                indent = " " * (15 + lead)
                width = 72 - len(indent)
            else:
                cur = f"{cur} {t}" if cur else t
        if cur:
            out.append(indent + cur)
        return out


def detect_format(lines: List[str], forced: str) -> Format:
    if forced in ("fixed", "free"):
        return Format(forced == "fixed")
    for line in lines[:50]:
        if re.match(r"\s*>>\s*SOURCE\s+(FORMAT\s+)?(IS\s+)?FREE", line, re.IGNORECASE):
            return Format(False)
        if re.match(r"\s*>>\s*SOURCE\s+(FORMAT\s+)?(IS\s+)?FIXED", line, re.IGNORECASE):
            return Format(True)
    for line in lines:
        m = re.search(r"\b(IDENTIFICATION|ID)\s+DIVISION\b", line, re.IGNORECASE)
        if m:
            return Format(m.start() >= 7)
    return Format(True)


# --------------------------------------------------------------------------
# Merging a suite into the program under test
# --------------------------------------------------------------------------


def find_line(lines, fmt, pattern, start=0, stop=None) -> Optional[int]:
    rx = re.compile(pattern, re.IGNORECASE)
    for i in range(start, len(lines) if stop is None else stop):
        if rx.search(fmt.code(lines[i])):
            return i
    return None


def generate(suite: Suite, program: Path, fmt_choice: str = "auto", start_case: int = 1) -> str:
    """Return the merged COBOL source that runs suite.cases[start_case-1:]."""
    src = str(suite.path)
    lines = program.read_text(encoding="utf-8", errors="replace").splitlines()
    fmt = detect_format(lines, fmt_choice)
    E = fmt.emit

    pd = find_line(lines, fmt, r"\bPROCEDURE\s+DIVISION\b")
    if pd is None:
        raise CutError(f"{program}: no PROCEDURE DIVISION found")
    # the header runs to the first period (USING lists can span lines)
    pd_end, header = pd, ""
    while True:
        header += " " + fmt.code(lines[pd_end])
        if re.search(r"\.(\s|$)", header[header.upper().find("PROCEDURE"):]):
            break
        pd_end += 1
        if pd_end >= len(lines):
            raise CutError(f"{program}: PROCEDURE DIVISION header has no period")
    after_header = header.split(".", 1)[1] if "." in header else ""
    has_using = re.search(r"\bUSING\b", header, re.IGNORECASE) is not None

    out: List[str] = []
    ws = find_line(lines, fmt, r"\bWORKING-STORAGE\s+SECTION\b", 0, pd)
    ls = find_line(lines, fmt, r"\bLINKAGE\s+SECTION\b", 0, pd)
    lo = find_line(lines, fmt, r"\bLOCAL-STORAGE\s+SECTION\b", 0, pd)
    dd = find_line(lines, fmt, r"\bDATA\s+DIVISION\b", 0, pd)
    if lo is not None and ls is not None and lo < ls and has_using:
        # the LINKAGE items join WORKING-STORAGE, which must precede LOCAL-STORAGE
        lines = lines[:lo] + lines[ls:pd] + lines[lo:ls] + lines[pd:]
        ls = lo

    def our_storage() -> List[str]:
        res = E("01 CUT-CASE PIC 9(4) VALUE 0.", area_a=True)
        for lineno, text in suite.storage:
            area_a = bool(re.match(r"(01|1|77|66)\b", text))
            res += E(text, area_a=area_a, src=f"{src}:{lineno}")
        return res

    for i in range(pd):
        line = lines[i]
        if i == ls and has_using:
            # the program becomes the main program: its parameters live in WORKING-STORAGE
            out.append("      *> cutlass: LINKAGE SECTION items moved to WORKING-STORAGE"
                       if fmt.fixed else "*> cutlass: LINKAGE SECTION items moved to WORKING-STORAGE")
            if ws is None:
                out += E("WORKING-STORAGE SECTION.", area_a=True)
                out += our_storage()
            continue
        out.append(line)
        if i == ws:
            out += our_storage()
    if ws is None and not (ls is not None and has_using):
        if dd is None:
            out += E("DATA DIVISION.", area_a=True)
        # WORKING-STORAGE must precede LOCAL-STORAGE and LINKAGE
        first = min((i for i in (lo, ls) if i is not None), default=None)
        if first is not None:
            idx = len(out) - (pd - first)
            out[idx:idx] = E("WORKING-STORAGE SECTION.", area_a=True) + our_storage()
        else:
            out += E("WORKING-STORAGE SECTION.", area_a=True)
            out += our_storage()

    out += E("PROCEDURE DIVISION.", area_a=True)
    rest = lines[pd_end + 1:]
    if after_header.strip():
        rest.insert(0, (" " * 11 if fmt.fixed else "") + after_header.strip())

    # DECLARATIVES must come first
    uses_sections = any(re.match(r"\s*[A-Z0-9][A-Z0-9-]*\s+SECTION\s*\.", fmt.code(l), re.IGNORECASE) for l in rest)
    if rest and find_line(rest, fmt, r"^\s*DECLARATIVES\s*\.", 0, min(len(rest), 5)) is not None:
        end = find_line(rest, fmt, r"\bEND\s+DECLARATIVES\b")
        if end is None:
            raise CutError(f"{program}: DECLARATIVES without END DECLARATIVES")
        out += rest[: end + 1]
        rest = rest[end + 1:]

    # mocks: a guard at the top of each mocked paragraph/section
    rest = insert_mocks(suite, rest, fmt, program)

    if uses_sections:
        out += E("CUT-TESTS SECTION.", area_a=True)
    out += E("CUT-DRIVER.", area_a=True)
    out += E(f'DISPLAY "{MARK}START"')
    for case in suite.cases[start_case - 1:]:
        n = f"{case.num:04d}"
        out += E(f"MOVE {case.num} TO CUT-CASE")
        out += E(f'DISPLAY "{MARK}BEGIN:{n}"')
        if suite.before:
            out += E("PERFORM CUT-BEFORE-EACH")
        out += E(f"PERFORM CUT-T{n}")
        if suite.after:
            out += E("PERFORM CUT-AFTER-EACH")
        out += E(f'DISPLAY "{MARK}END:{n}"')
    out += E(f'DISPLAY "{MARK}DONE"')
    out += E("STOP RUN.")

    def body(name: str, stmts: List[Tuple[int, str]]) -> List[str]:
        res = E(f"{name}.", area_a=True)
        for lineno, text in stmts:
            if text.startswith("\0EXPECT "):
                exp = suite.expects[int(text.split()[1])]
                for stmt in lower_expect(exp, src):
                    res += E(stmt, src=f"{src}:{lineno}")
            else:
                res += E(text, src=f"{src}:{lineno}")
        res += E("CONTINUE.")
        return res

    if suite.before:
        out += body("CUT-BEFORE-EACH", suite.before)
    if suite.after:
        out += body("CUT-AFTER-EACH", suite.after)
    for case in suite.cases[start_case - 1:]:
        out += body(f"CUT-T{case.num:04d}", case.body)
    for mock in suite.mocks:
        out += body(f"CUT-MOCK-{mock.mid:04d}", mock.body)

    # code before the first paragraph must not join our last paragraph
    first = next((fmt.code(l) for l in rest if fmt.code(l).strip()), "")
    if first and not re.match(r"\s*[A-Z0-9][A-Z0-9-]*(\s+SECTION)?\s*\.\s*$", first, re.IGNORECASE):
        out += E("CUT-ORIGINAL-ENTRY.", area_a=True)
    out += rest
    return "\n".join(out) + "\n"


def insert_mocks(suite: Suite, rest: List[str], fmt: Format, program: Path) -> List[str]:
    if not suite.mocks:
        return rest
    by_target: Dict[Tuple[str, str], List[Mock]] = {}
    for m in suite.mocks:
        by_target.setdefault((m.kind, m.name), []).append(m)
    out = []
    found = set()
    for line in rest:
        code = fmt.code(line)
        m = re.match(r"\s*([A-Z0-9][A-Z0-9-]*)(\s+SECTION)?\s*\.(.*)$", code, re.IGNORECASE)
        key = None
        if m:
            key = ("SECTION" if m.group(2) else "PARAGRAPH", m.group(1).upper())
        if key not in by_target:
            out.append(line)
            continue
        found.add(key)
        tail = m.group(3).strip()
        out.append(line if not tail else line[: len(line) - len(code)] + code[: m.end(2) if m.group(2) else m.end(1)] + ".")
        exit_kind = "EXIT SECTION" if key[0] == "SECTION" else "EXIT PARAGRAPH"
        mocks = sorted(by_target[key], key=lambda x: x.case is None)  # per-case first
        for mk in mocks:
            if mk.case is None:
                out += fmt.emit(f"PERFORM CUT-MOCK-{mk.mid:04d}")
                out += fmt.emit(exit_kind)
                break
            out += fmt.emit(f"IF CUT-CASE = {mk.case}")
            out += fmt.emit(f"   PERFORM CUT-MOCK-{mk.mid:04d}")
            out += fmt.emit(f"   {exit_kind}")
            out += fmt.emit("END-IF")
        out += fmt.emit("CONTINUE.") if not tail else fmt.emit(tail)
    for key, mocks in by_target.items():
        if key not in found:
            raise CutError(f"{suite.path}:{mocks[0].line}: MOCK {key[0]} {key[1]}: no such {key[0].lower()} in {program}")
    return out


# --------------------------------------------------------------------------
# Compilers
# --------------------------------------------------------------------------


def which_or(name: str, default: str) -> str:
    return shutil.which(name) or default


def tool_path(p: str) -> str:
    """Tests run in the program's directory, so make relative tool paths absolute."""
    return str(Path(p).resolve()) if os.sep in p and Path(p).exists() else p


def include_dirs(srcdir: Path, extra: List[str]) -> List[Path]:
    """Copybook directories: the program's own, its usual subdirectories, then -I."""
    dirs = [srcdir] + [srcdir / d for d in ("copy", "copylib", "copybooks", "cpy") if (srcdir / d).is_dir()]
    return dirs + [Path(d).resolve() for d in extra]


@dataclass
class Compiler:
    name: str
    compile: Optional[str]  # template: {src} {exe} {dir} {srcdir} {free}; None = run-only
    run: str
    includes: List[str] = field(default_factory=list)

    def commands(self, src: Path, exe: Path, fixed: bool):
        free = {
            "gnucobol": "" if fixed else "-free",
            "gcobol": "-ffixed-form" if fixed else "-ffree-form",
        }.get(self.name, "" if fixed else "-free")
        env = {
            "src": shlex.quote(str(src)),
            "exe": shlex.quote(str(exe)),
            "dir": shlex.quote(str(exe.parent)),
            "srcdir": shlex.quote(str(src.parent)),
            "free": free,
            "includes": " ".join(f"-I {shlex.quote(str(d))}" for d in include_dirs(src.parent, self.includes)),
        }
        c = self.compile.format(**env) if self.compile else None
        return c, self.run.format(**env)


def make_compiler(name: str, args) -> Compiler:
    c = _make_compiler(name, args)
    c.includes = args.include or []
    return c


def _make_compiler(name: str, args) -> Compiler:
    py = shlex.quote(sys.executable)
    if name == "gnucobol":
        cobc = os.environ.get("COBC", "cobc")
        return Compiler(name, f"{cobc} -x {{free}} {args.cobc_flags} {{includes}} -o {{exe}} {{src}}", "{exe}")
    if name == "gcobol":
        gc = os.environ.get("GCOBOL", "gcobol")
        return Compiler(name, f"{gc} {{free}} {args.gcobol_flags} {{includes}} -o {{exe}} {{src}}", "{exe}")
    if name == "cobol2rust":
        c2r = args.cobol2rust or os.environ.get("COBOL2RUST") or which_or("cobol2rust.py", "cobol2rust.py")
        rustc = os.environ.get("RUSTC", "rustc")
        c2r = tool_path(c2r)
        if c2r.endswith(".py"):
            c2r = f"{py} {shlex.quote(c2r)}"
        return Compiler(
            name,
            f"{c2r} {{src}} -o {{exe}}.rs && {rustc} -O --edition 2021 {{exe}}.rs -o {{exe}}",
            "{exe}",
        )
    if name == "ferrobol":
        fb = args.ferrobol or os.environ.get("FERROBOL") or "ferrobol"
        return Compiler(name, None, f"{shlex.quote(tool_path(fb))} {{src}}")
    if name == "custom":
        if not args.run_cmd:
            raise CutError("--compiler custom needs --run-cmd (and usually --compile-cmd)")
        return Compiler(name, args.compile_cmd, args.run_cmd)
    raise CutError(f"unknown compiler '{name}': use gnucobol, gcobol, cobol2rust, ferrobol or custom")


# --------------------------------------------------------------------------
# Running
# --------------------------------------------------------------------------


@dataclass
class Failure:
    expect: Expect
    actual: Optional[str] = None
    expected: Optional[str] = None


@dataclass
class Result:
    case: Case
    status: str = "notrun"  # pass, fail, error, notrun
    failures: List[Failure] = field(default_factory=list)
    error: str = ""
    stdout: List[str] = field(default_factory=list)


@dataclass
class SuiteRun:
    suite: Suite
    compiler: str
    program: Path
    results: List[Result]
    seconds: float = 0.0
    log: str = ""

    def count(self, status: str) -> int:
        return sum(1 for r in self.results if r.status == status)


def resolve_program(suite: Suite, override: Optional[str]) -> Path:
    if override:
        return Path(override)
    if suite.program:
        p = (suite.path.parent / suite.program)
        if not p.exists():
            raise CutError(f"{suite.path}:{suite.program_line}: PROGRAM {suite.program}: file not found ({p})")
        return p
    for ext in (".cbl", ".cob", ".CBL", ".COB", ".cobol"):
        p = suite.path.with_suffix(ext)
        if p.exists():
            return p
    raise CutError(f"{suite.path}: no program to test; add PROGRAM \"file.cbl\" or put {suite.path.stem}.cbl next to it")


def sh(cmd: str, timeout: float, cwd: Path):
    """Run a shell command; on timeout kill its whole process group. rc None = timed out."""
    p = subprocess.Popen(cmd, shell=True, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         stdin=subprocess.DEVNULL, start_new_session=os.name != "nt")
    try:
        out, err = p.communicate(timeout=timeout)
        rc = p.returncode
    except subprocess.TimeoutExpired:
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
            else:
                os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            p.kill()
        out, err = p.communicate()
        rc = None
    return rc, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


def run_suite(suite: Suite, compiler: Compiler, args) -> SuiteRun:
    program = resolve_program(suite, args.program).resolve()
    results = [Result(case=c) for c in suite.cases]
    run = SuiteRun(suite, compiler.name, program, results)
    t0 = time.monotonic()
    fixed = detect_format(program.read_text(errors="replace").splitlines(), args.format).fixed
    build = Path(tempfile.mkdtemp(prefix="cutlass-"))
    start = 1
    try:
        while start <= len(suite.cases):
            text = generate(suite, program, args.format, start)
            # next to the program, so COPY members resolve for every compiler
            gen = program.parent / f".cutlass-{program.stem}-{os.getpid()}.cbl"
            gen.write_text(text, encoding="utf-8")
            if args.keep:
                kept = Path(args.keep) / f"{suite.path.stem}.{compiler.name}.cbl"
                kept.parent.mkdir(parents=True, exist_ok=True)
                kept.write_text(text, encoding="utf-8")
            exe = build / f"t{start}"
            ccmd, rcmd = compiler.commands(gen, exe, fixed)
            try:
                if ccmd:
                    rc, out, err = sh(ccmd, args.timeout, program.parent)
                    if rc != 0:
                        msg = f"compile failed ({compiler.name}):\n$ {ccmd}\n{out}{err}".rstrip()
                        for r in results[start - 1:]:
                            r.status, r.error = "error", msg
                        run.log += msg + "\n"
                        break
                rc, out, err = sh(rcmd, args.timeout, program.parent)
            finally:
                if not args.keep_generated:
                    gen.unlink(missing_ok=True)
            current, done = parse_output(out, suite, results)
            if done:
                break
            # the program stopped inside a test case (STOP RUN, abend, timeout)
            if current is None:
                why = "timed out" if rc is None else f"exit code {rc}"
                msg = f"program ended before any test ran ({why})\n{out}{err}".rstrip()
                for r in results[start - 1:]:
                    r.status, r.error = "error", msg
                break
            r = results[current - 1]
            if rc is None:
                why = f"timed out after {args.timeout:g}s (raise it with --timeout)"
            else:
                why = f"program ended with exit code {rc} during this test (STOP RUN, GOBACK or a runtime error?)"
            r.status = "error"
            r.error = f"{why}\n{err}".rstrip()
            start = current + 1
    finally:
        shutil.rmtree(build, ignore_errors=True)
    run.seconds = time.monotonic() - t0
    return run


def parse_output(out: str, suite: Suite, results: List[Result]):
    """Update results from one run's stdout. Returns (case still open, done)."""
    current = None
    last: Optional[Failure] = None
    by_expect = {}
    for c in suite.cases:
        for _, t in c.body:
            if t.startswith("\0EXPECT "):
                by_expect[int(t.split()[1])] = c.num
    for line in out.splitlines():
        if not line.startswith(MARK):
            if current is not None:
                results[current - 1].stdout.append(line)
            continue
        tag, _, rest = line[len(MARK):].partition(":")
        if tag == "BEGIN":
            current = int(rest)
            results[current - 1].status = "pass"
        elif tag == "END":
            current = None
        elif tag == "DONE":
            return None, True
        elif tag == "FAIL" and current is not None:
            exp = suite.expects[int(rest)]
            last = Failure(exp)
            r = results[current - 1]
            r.failures.append(last)
            r.status = "fail"
        elif tag in ("ACT", "EXP") and last is not None:
            v = rest[1:-1] if rest.startswith("[") and rest.endswith("]") else rest
            if tag == "ACT":
                last.actual = v
            else:
                last.expected = v
    return current, False


# --------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------


def color(enabled: bool):
    def c(code: str, s: str) -> str:
        return f"\033[{code}m{s}\033[0m" if enabled else s
    return c


def failure_text(f: Failure, src: Path) -> str:
    s = f"{src}:{f.expect.line}: {f.expect.text}"
    if f.actual is not None:
        s += f"\n    actual:   [{f.actual}]"
    if f.expected is not None:
        s += f"\n    expected: [{f.expected}]"
    return s


def print_run(run: SuiteRun, c, multi: bool, verbose: bool):
    label = f"{run.suite.name}" + (f" [{run.compiler}]" if multi else "")
    print(c("1", label) + c("2", f"  ({run.suite.path} -> {run.program.name})"))
    shown = set()
    for r in run.results:
        mark = {"pass": c("32", "  PASS"), "fail": c("31", "  FAIL"), "error": c("35", "  ERROR"),
                "notrun": c("33", "  SKIP")}[r.status]
        print(f"{mark}  {r.case.name}")
        for f in r.failures:
            print("        " + failure_text(f, run.suite.path).replace("\n", "\n        "))
        if r.error and (verbose or r.error not in shown):
            print("        " + r.error.replace("\n", "\n        "))
            shown.add(r.error)
        if verbose and r.stdout:
            print("        stdout: " + "\n                ".join(r.stdout))


def rel(p: Path) -> str:
    try:
        return os.path.relpath(p)
    except ValueError:  # another drive on Windows
        return str(p)


def write_junit(runs: List[SuiteRun], path: str, multi: bool):
    root = ET.Element("testsuites")
    tot = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0}
    total_time = 0.0
    host = socket.gethostname()
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    for run in runs:
        name = run.suite.name + (f" [{run.compiler}]" if multi else "")
        counts = {
            "tests": len(run.results),
            "failures": run.count("fail"),
            "errors": run.count("error"),
            "skipped": run.count("notrun"),
        }
        for k in tot:
            tot[k] += counts[k]
        total_time += run.seconds
        ts = ET.SubElement(root, "testsuite", name=name, timestamp=stamp, hostname=host,
                           time=f"{run.seconds:.3f}", **{k: str(v) for k, v in counts.items()})
        props = ET.SubElement(ts, "properties")
        ET.SubElement(props, "property", name="compiler", value=run.compiler)
        ET.SubElement(props, "property", name="program", value=rel(run.program))
        classname = run.suite.path.stem + (f".{run.compiler}" if multi else "")
        for r in run.results:
            tc = ET.SubElement(ts, "testcase", name=r.case.name, classname=classname,
                               file=str(run.suite.path), line=str(r.case.line))
            if r.status == "fail":
                for f in r.failures:
                    el = ET.SubElement(tc, "failure", message=f.expect.text, type="EXPECT")
                    el.text = failure_text(f, run.suite.path)
            elif r.status == "error":
                el = ET.SubElement(tc, "error", message=r.error.splitlines()[0] if r.error else "error",
                                   type="ERROR")
                el.text = r.error
            elif r.status == "notrun":
                ET.SubElement(tc, "skipped")
            if r.stdout:
                ET.SubElement(tc, "system-out").text = "\n".join(r.stdout)
        if run.log:
            ET.SubElement(ts, "system-err").text = run.log
    for k, v in tot.items():
        root.set(k, str(v))
    root.set("time", f"{total_time:.3f}")
    tree = ET.ElementTree(root)
    if hasattr(ET, "indent"):
        ET.indent(tree)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tree.write(path, encoding="utf-8", xml_declaration=True)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def find_suites(paths: List[str]) -> List[Path]:
    found = []
    for p in paths:
        path = Path(p)
        if path.is_dir():
            found += sorted(x for x in path.rglob("*.cut") if not any(s.startswith(".") for s in x.parts))
        elif path.exists():
            found.append(path)
        else:
            raise CutError(f"{p}: no such file or directory")
    return found


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        prog="cutlass",
        description="Run COBOL unit tests (.cut suites) against one or more COBOL compilers.",
        epilog="Exit status: 0 all passed, 1 a test failed or errored, 2 usage or suite error.",
    )
    ap.add_argument("paths", nargs="*", default=["."], help=".cut files or directories (searched recursively)")
    ap.add_argument("-c", "--compiler", default="gnucobol",
                    help="comma-separated: gnucobol, gcobol, cobol2rust, ferrobol, custom (default gnucobol)")
    ap.add_argument("--junit", metavar="FILE", help="write JUnit XML here")
    ap.add_argument("--program", help="program under test (overrides PROGRAM and the NAME.cbl convention)")
    ap.add_argument("--format", choices=["auto", "fixed", "free"], default="auto", help="source format of the program")
    ap.add_argument("-I", "--include", action="append", metavar="DIR",
                    help="copybook directory (repeatable; the program's dir and its copy/, copylib/, "
                         "copybooks/ and cpy/ subdirectories are searched already)")
    ap.add_argument("--emit", action="store_true", help="print the merged COBOL program and exit")
    ap.add_argument("--keep", metavar="DIR", help="also save each merged program in DIR")
    ap.add_argument("--keep-generated", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--timeout", type=float, default=120, help="seconds per compile or run (default 120)")
    ap.add_argument("--cobc-flags", default="", help="extra flags for cobc")
    ap.add_argument("--gcobol-flags", default="", help="extra flags for gcobol")
    ap.add_argument("--cobol2rust", metavar="PATH", help="cobol2rust.py (or $COBOL2RUST)")
    ap.add_argument("--ferrobol", metavar="PATH", help="ferrobol binary (or $FERROBOL)")
    ap.add_argument("--compile-cmd", help="custom compiler: command with {src} {exe} {srcdir} {includes} {free}")
    ap.add_argument("--run-cmd", help="custom compiler: command that runs the test, e.g. {exe}")
    ap.add_argument("-v", "--verbose", action="store_true", help="show each test's DISPLAY output")
    ap.add_argument("--no-color", action="store_true")
    ap.add_argument("--version", action="version", version=f"cutlass {__version__}")
    args = ap.parse_args(argv)

    try:
        suites = [parse_suite(p) for p in find_suites(args.paths)]
        if not suites:
            print("cutlass: no .cut files found", file=sys.stderr)
            return 2
        if args.emit:
            for s in suites:
                sys.stdout.write(generate(s, resolve_program(s, args.program), args.format))
            return 0
        compilers = [make_compiler(n.strip(), args) for n in args.compiler.split(",") if n.strip()]
        runs = []
        multi = len(compilers) > 1
        c = color(sys.stdout.isatty() and not args.no_color and "NO_COLOR" not in os.environ)
        for s in suites:
            for comp in compilers:
                run = run_suite(s, comp, args)
                runs.append(run)
                print_run(run, c, multi, args.verbose)
    except CutError as e:
        print(f"cutlass: {e}", file=sys.stderr)
        return 2

    if args.junit:
        write_junit(runs, args.junit, multi)
    n = sum(len(r.results) for r in runs)
    p = sum(r.count("pass") for r in runs)
    f = sum(r.count("fail") for r in runs)
    e = sum(r.count("error") for r in runs)
    secs = sum(r.seconds for r in runs)
    summary = f"{n} tests: {p} passed, {f} failed, {e} errors ({secs:.1f}s)"
    print(c("32" if p == n else "31", summary))
    return 0 if p == n else 1


if __name__ == "__main__":
    sys.exit(main())
