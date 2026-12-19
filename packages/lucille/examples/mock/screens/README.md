# Screens: a CICS session, screen by screen

Two online programs and one scenario for `lu mock screens`:

| File | What it is |
|---|---|
| `src/BANKSGN.cbl` | Transaction `SGON`: the sign-on screen. Reads the user from file `USERS` and hands a signed-on user to `BANKMENU` with `XCTL`. |
| `src/BANKMENU.cbl` | Transaction `MENU`: greets the user by the name in the COMMAREA. PF3 goes back to `BANKSGN`. |
| `bms/BANKSET.bms`, `copybooks/BANKSET.cpy` | The two maps and their symbolic maps. |
| `data/users.txt` | File `USERS`: 36-byte records, the user id in bytes 1 to 8. |
| `signon.screens` | The scenario: the sign-on screen, a wrong password, an unknown user, a sign-on that reaches the menu, and PF3 back. |

```bash
lu mock screens signon.screens --show-screens
```

Both programs are compiled and run as they are. Nothing is mocked: the
session answers their `EXEC CICS` commands and keeps the screen, the
COMMAREA and the file between turns. See
[`docs/mock/screens.md`](../../../docs/mock/screens.md).
