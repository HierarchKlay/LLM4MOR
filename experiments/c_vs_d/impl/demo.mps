NAME          ACTIVATION
ROWS
 N  COST
 L  PICK
 G  LINKA
 G  LINKB
COLUMNS
    A         COST                -6   PICK                 1
    A         LINKA               -1
    B         COST                -5   PICK                 1
    B         LINKB               -1
    Y         COST                 4   LINKA                1
    Y         LINKB                1
RHS
    R         PICK                 1
BOUNDS
 BV B         A
 BV B         B
 BV B         Y
ENDATA
