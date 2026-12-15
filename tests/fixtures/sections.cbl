       IDENTIFICATION DIVISION.
       PROGRAM-ID. SECTIONS.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       COPY "counters.cpy".
       PROCEDURE DIVISION.
           DISPLAY "main line before any paragraph"
           PERFORM INIT-SECTION
           PERFORM WORK-SECTION
           STOP RUN.
       INIT-SECTION SECTION.
       INIT-PARA.
           MOVE 0 TO CT-TOTAL
           MOVE 0 TO CT-CALLS.
       WORK-SECTION SECTION.
       WORK-1.
           ADD 1 TO CT-CALLS
           PERFORM AUDIT-SECTION
           ADD 10 TO CT-TOTAL.
       WORK-2.
           ADD 5 TO CT-TOTAL.
       AUDIT-SECTION SECTION.
       AUDIT-1.
           ADD 1000 TO CT-TOTAL.
