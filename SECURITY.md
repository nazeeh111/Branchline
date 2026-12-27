# Trust model

Run Branchline only on trusted plans and checkouts. Cargo may run arbitrary dependency build scripts and procedural macros, including offline. A wrapper, temporary directory or timeout is not a security sandbox. Evaluate untrusted releases or generated revisions in disposable, network-isolated runners without credentials, persistent caches or access to sensitive files.

Reports can contain file paths, diagnostics and source code. Self-profiles may expose compiler arguments. Inspect evidence before publishing. Replay executes the manifest and code in a witness directory.

Report security issues using GitHub private vulnerability reporting when available. Avoid posting sensitive reproductions to public issues.
