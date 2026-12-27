# Compiler receipts

These files come from [the native experiment](https://github.com/nazeeh111/Branchline/actions/runs/52156680185) on [c4ccf55](https://github.com/nazeeh111/Branchline/commit/c4ccf5583f74daa4a659fe9ef541aa86b912766c). SHA-256 of the original ZIP is `9fb832eeb4d1f2ff92b3c13831e57cec1888ba5060164c68bf45eaa518e2f878`. Each report carries the complete guard table, compiler reads, run statuses and audit observations. Each `events.json` summarizes profile events by owner. See [how to interpret and reproduce them](../../../compiler/README.md).

```sh
python3 evaluation/verify.py evaluation/results/native/plain
python3 evaluation/verify.py evaluation/results/native/incremental
```

This archive contains the receipts only. The linked workflow regenerates and replays the associated Cargo projects.
