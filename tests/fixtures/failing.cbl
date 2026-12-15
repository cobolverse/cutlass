       IDENTIFICATION DIVISION.
       PROGRAM-ID. FAILING.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-A   PIC 9(4) VALUE 0.
       01 WS-B   PIC 9(4) VALUE 0.
       01 WS-S   PIC X(10) VALUE SPACES.
       PROCEDURE DIVISION.
       MAIN-PARA.
           STOP RUN.
       DOUBLE-IT.
           COMPUTE WS-B = WS-A * 2.
       BUGGY-DOUBLE.
           COMPUTE WS-B = WS-A * 2 + 1.
       QUIT-EARLY.
           DISPLAY "about to STOP RUN"
           STOP RUN.
       SPIN.
           PERFORM UNTIL WS-A > 9999
               MOVE 0 TO WS-A
           END-PERFORM.
