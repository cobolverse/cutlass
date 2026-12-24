# cutlass

**COBOL Unit Tests, Lightly Assembled, Shell-Scripted.** Unit tests for COBOL,
written in COBOL, run on whichever COBOL compiler you have, reported as JUnit
XML for CI.

**Site: [cobolverse.github.io/cutlass](https://cobolverse.github.io/cutlass/)**, with real run output, the merged
program cutlass compiles, and a pass/fail matrix across compilers, all regenerated on every push.

```cobol
       TESTSUITE "Payroll calculations"
       PROGRAM "payroll.cbl"

       BEFORE-EACH
           MOVE 0 TO WS-GROSS

       TESTCASE "overtime is paid at time and a half"
           MOVE 44 TO WS-HOURS
           MOVE 25 TO WS-RATE
           PERFORM CALC-GROSS
           EXPECT WS-OVERTIME TO BE 4
           EXPECT WS-GROSS TO BE 1150
```

```console
$ python3 cutlass.py examples/payroll.cut -c gnucobol,cobol2rust,ferrobol --junit build/junit.xml
Payroll calculations [gnucobol]  (examples/payroll.cut -> payroll.cbl)
  PASS  a normal week is hours times rate
  PASS  overtime is paid at time and a half
  ...
12 tests: 12 passed, 0 failed, 0 errors (0.5s)
```

A failure names the line and shows the value:

```
  FAIL  a wrong value shows actual
        tests/fixtures/failing.cut:10: EXPECT WS-B TO BE 42
            actual:   [0043]
```

One Python file, no dependencies (3.8+). Copy `cutlass.py` into your repo or
run it from a checkout.

## How it works

A test suite (`NAME.cut`) is merged into the program under test. The program's
PROCEDURE DIVISION gets a small driver in front, which PERFORMs each test case
as a paragraph, and the program's own paragraphs follow unchanged. Tests can
therefore MOVE to the program's WORKING-STORAGE and PERFORM its paragraphs and
sections directly, without changing the program or splitting it into
subprograms. Each `EXPECT` becomes an `IF` that DISPLAYs a marker line on
failure; cutlass compiles and runs the merged program and reads those lines.

The merged program uses only `MOVE`, `IF`, `PERFORM`, `DISPLAY` and
`STOP RUN`: no CALL, no intrinsic functions, no extensions. That is why the
same suite runs on compilers with very different coverage, including
cobol2rust, which has no CALL at all.

- **Crashes don't stop the suite.** If a test hits `STOP RUN`, `GOBACK`, an abend or
  the `--timeout`, that test is an error, and cutlass rebuilds the program to
  resume with the next test.
- **Subprograms are testable.** If the PROCEDURE DIVISION has `USING`, the
  LINKAGE SECTION items are moved into WORKING-STORAGE so tests can set them;
  LOCAL-STORAGE stays, after it.
- **Layout is kept.** Fixed or free format is detected (`>>SOURCE FORMAT`, or
  where `IDENTIFICATION DIVISION` starts) and generated lines wrap to fit
  column 72. DECLARATIVES stay first. `COPY` members resolve as usual: the
  merged file is written next to the program for the duration of the run.

## Writing tests

| Keyword | Meaning |
|---|---|
| `TESTSUITE "name"` | The suite's name in reports (default: the file name). |
| `PROGRAM "file.cbl"` | The program under test, relative to the `.cut` file. Default: `NAME.cbl` or `NAME.cob` next to it. |
| `WORKING-STORAGE` | Data items for the tests, added to the program's WORKING-STORAGE. |
| `BEFORE-EACH` / `AFTER-EACH` | Statements run around every test case. WORKING-STORAGE is *not* reset between tests, so reset what matters here. |
| `TESTCASE "name"` | A test case: any COBOL statements, plus `EXPECT`. |
| `MOCK PARAGRAPH x` ... `END-MOCK` | Replace paragraph `x` (or `MOCK SECTION x`) for this test case; outside a `TESTCASE`, for all of them. |

A block runs until the next keyword. `*>` starts a comment. Mixed case and
COBOL Check's spellings (`BEFORE EACH` ... `END-BEFORE`, `TestCase`) are
accepted; the syntax is modelled on [COBOL Check](https://github.com/openmainframeproject/cobol-check)'s.

### EXPECT

| Form | Generated test |
|---|---|
| `EXPECT X TO BE 42` / `TO EQUAL` | `X = 42` (shows X's value on failure; and the right side's, if it is an identifier) |
| `EXPECT X NOT TO BE "A"` | `NOT (X = "A")` |
| `EXPECT FLAG TO BE TRUE` / `FALSE` | an 88-level condition name |
| `EXPECT X TO BE NUMERIC` | class conditions: `NUMERIC`, `ALPHABETIC`, `POSITIVE`, ... |
| `EXPECT X >= Y` | any COBOL condition; one comparison shows both sides |
| `EXPECT (A = 1 AND B = 2) OR C > 3` | compound conditions |

Assertions are soft: a failing `EXPECT` is reported and the test carries on, so
one run shows every failure. Anything a test DISPLAYs is kept as that test's
`system-out` in the JUnit XML (`-v` prints it too).

### Mocks

```cobol
       TESTCASE "the bonus lookup never touches the file"
           MOCK PARAGRAPH LOOKUP-BONUS-RATE
               MOVE 10 TO WS-BONUS-PCT
           END-MOCK
           PERFORM CALC-BONUS
           EXPECT WS-BONUS TO BE 200
```

A mock puts a guard at the top of the paragraph (`IF CUT-CASE = n PERFORM
mock EXIT PARAGRAPH END-IF`), so it needs `EXIT PARAGRAPH` / `EXIT SECTION`
(COBOL 2002). GnuCOBOL, gcobol and cobol2rust have it; ferrobol does not yet.

## Compilers

`-c` takes a comma-separated list; each suite runs on each compiler and the
JUnit suites are named `Suite [compiler]`. That makes cutlass a differential
tester too: the same expectations, checked on every back end.

| `-c` | Command | Notes |
|---|---|---|
| `gnucobol` (default) | `cobc -x` (`$COBC`, `--cobc-flags`) | `apt install gnucobol3`. Tested with 3.1.2. |
| `gcobol` | `gcobol` (`$GCOBOL`, `--gcobol-flags`) | GCC 15+. Not yet tested in CI (no Ubuntu 24.04 package). |
| `cobol2rust` | `cobol2rust.py` then `rustc -O` | `--cobol2rust PATH` or `$COBOL2RUST`. Fixed format only. |
| `ferrobol` | `ferrobol prog.cbl` (bytecode VM) | `--ferrobol PATH` or `$FERROBOL`. No mocks (no `EXIT PARAGRAPH`). |
| `custom` | `--compile-cmd`, `--run-cmd` | Templates with `{src}`, `{exe}`, `{srcdir}`, `{includes}`, `{free}`. |

Copybooks are searched in the program's directory, its `copy/`, `copylib/`,
`copybooks/` and `cpy/` subdirectories, and any `-I DIR`.

## Options

```
cutlass [paths...]          .cut files or directories (default: .)
  -c, --compiler LIST       gnucobol,gcobol,cobol2rust,ferrobol,custom
  --junit FILE              write JUnit XML
  --program FILE            program under test, overriding PROGRAM
  --format auto|fixed|free  source format of the program
  -I, --include DIR         copybook directory
  --emit                    print the merged program and exit
  --keep DIR                also save each merged program in DIR
  --timeout SECONDS         per compile or run (default 120)
  -v, --verbose             show each test's DISPLAY output
```

Exit status: 0 when every test passed, 1 when any failed or errored, 2 for a
broken suite (with `file:line`).

## CI

```yaml
      - run: sudo apt-get install -y gnucobol3
      - run: python3 cutlass.py tests --junit build/junit.xml
      - uses: actions/upload-artifact@v4
        if: always()
        with: { name: junit, path: build/junit.xml }
```

Any JUnit consumer (GitHub test reporters, GitLab, Jenkins) reads the file.

## Limits

- One program per source file is tested: the first PROCEDURE DIVISION.
- Tests share the program's WORKING-STORAGE; use `BEFORE-EACH`.
- A long literal in a test must fit on one line (61 columns in fixed format).
- Mocking `CALL`s to other programs is not supported yet (paragraphs and sections are).

## Developing

```
python3 tests/selftest.py
CUTLASS_COMPILERS=gnucobol,cobol2rust,ferrobol COBOL2RUST=... FERROBOL=... python3 tests/selftest.py
```

Fixture test names start with the outcome they must have (`pass:`, `fail:`,
`error:`); the self-test checks each against the JUnit XML. Suites in
`tests/bad/` must be rejected.

The site is `site/`: `python3 site/build.py` runs cutlass on the examples and writes
`build/site` (set `CUTLASS_COMPILERS`, `COBOL2RUST` and `FERROBOL` for the full
compiler matrix). `.github/workflows/pages.yml` deploys it from `main`.

## License

MIT
