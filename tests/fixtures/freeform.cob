>>SOURCE FORMAT IS FREE
*> A free-format program that is a subprogram: USING + LINKAGE.
IDENTIFICATION DIVISION.
PROGRAM-ID. freeform.
DATA DIVISION.
LINKAGE SECTION.
01 lk-in     PIC S9(5).
01 lk-out    PIC S9(5).
PROCEDURE DIVISION USING lk-in
                         lk-out.
    PERFORM negate-it
    GOBACK.
negate-it.
    COMPUTE lk-out = 0 - lk-in.
