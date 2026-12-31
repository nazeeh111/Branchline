# A hidden Rust regression

In the [first library](before/src/lib.rs), `Packet` implements `Display`, so a client can call `to_string()`. One edit changes the exported type. A second removes `Display` from the replacement. A third adds a compatibility method. The full change passes with both `fast` and `rescue`, but selecting only the first two edits fails.

Run this from the repository root after building the CLI.

```sh
target/release/branchline isolate examples/dispatch/before examples/dispatch/after \
  --probe 'let _: String = api::Packet.to_string();' \
  --vary fast,rescue --audit --patch --out work/dispatch
```

Exit 1 is expected. Open `work/dispatch/index.html`, select the two edits and try both settings of `rescue`. All 32 selections are checked by ordinary Cargo. The two joint rollback patches are alternatives. Each must pass on all four configurations and recover the original failure when reversed. See [the source guide](../../docs/isolate.md).
