# Field data (teams and residents)

The server reads two CSV files from this folder and copies them into the database (RDS on Huawei Cloud).
Edits are picked up on the next action, no restart needed.

| File | What | Columns |
|---|---|---|
| `teams.csv` | Field teams that can be sent to a leak; `phone` gets the mission link by SMS | `name,leader,phone,vehicle,base_label,base_lat,base_lon` (base optional) |
| `residents.csv` | Water subscribers warned by SMS when their zone loses water | `node,phone,lang,name` - `node` = network node (e.g. `n215`), `*` = every zone; `lang` = `ar`, `en` or `both` |

Start from the examples: copy `teams.example.csv` to `teams.csv` and `residents.example.csv` to `residents.csv`,
then put the real numbers. **`teams.csv` and `residents.csv` are not committed to git** (personal phone numbers, the
repository is public). On Huawei Cloud, copy them to the server next to the code (or mount them from OBS) and set
`TEAMS_FILE` / `RESIDENTS_FILE` if they live elsewhere.
