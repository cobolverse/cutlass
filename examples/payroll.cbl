      * payroll.cbl -- the program under test. It knows nothing about
      * cutlass: tests reach its WORKING-STORAGE and paragraphs.
       IDENTIFICATION DIVISION.
       PROGRAM-ID. PAYROLL.
       DATA DIVISION.
       WORKING-STORAGE SECTION.
       01 WS-HOURS        PIC 9(3)     VALUE 0.
       01 WS-RATE         PIC 9(3)V99  VALUE 0.
       01 WS-GROSS        PIC 9(5)V99  VALUE 0.
       01 WS-OVERTIME     PIC 9(3)     VALUE 0.
       01 WS-GRADE        PIC X(1)     VALUE SPACE.
          88 GRADE-SENIOR VALUE "S".
          88 GRADE-JUNIOR VALUE "J".
       01 WS-NAME         PIC X(20)    VALUE SPACES.
       01 WS-BONUS        PIC 9(5)V99  VALUE 0.
       PROCEDURE DIVISION.
       MAIN-LOGIC.
           MOVE 40 TO WS-HOURS
           MOVE 25 TO WS-RATE
           PERFORM CALC-GROSS
           DISPLAY "GROSS: " WS-GROSS
           STOP RUN.
       CALC-GROSS.
           IF WS-HOURS > 40
               COMPUTE WS-OVERTIME = WS-HOURS - 40
               COMPUTE WS-GROSS = 40 * WS-RATE
                   + WS-OVERTIME * WS-RATE * 1.5
           ELSE
               MOVE 0 TO WS-OVERTIME
               COMPUTE WS-GROSS = WS-HOURS * WS-RATE
           END-IF.
       SET-GRADE.
           IF WS-GROSS > 1000
               MOVE "S" TO WS-GRADE
           ELSE
               MOVE "J" TO WS-GRADE
           END-IF.
       CALC-BONUS.
           PERFORM LOOKUP-BONUS-RATE
           IF GRADE-SENIOR
               COMPUTE WS-BONUS = WS-GROSS / 10
           ELSE
               COMPUTE WS-BONUS = WS-GROSS / 20
           END-IF.
       LOOKUP-BONUS-RATE.
           DISPLAY "pretend this reads a VSAM file".
