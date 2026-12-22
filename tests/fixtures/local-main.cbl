      * LOCAL-STORAGE in a main program with no other storage.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. LOCMAIN.
       DATA DIVISION.
       LOCAL-STORAGE SECTION.
       01  LS-COUNT        PIC 9(4) VALUE 7.
       PROCEDURE DIVISION.
       MAIN-LINE.
           PERFORM COUNT-ONE
           STOP RUN.
       COUNT-ONE.
           ADD 1 TO LS-COUNT.
