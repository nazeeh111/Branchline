"""A separate executable control for the serde_json migration example, never part of the CLI."""

import json
import os
import subprocess

from migration_evidence import reconstruct
from project_evidence import manifest
from sources import git, restore, snapshot
from verify import require

MAIN = """use std::io::{self,Write};

struct Short(Vec<u8>);
impl Write for Short {
    fn write(&mut self,bytes:&[u8])->io::Result<usize>{
        let length=bytes.len().min(1);
        self.0.extend_from_slice(&bytes[..length]);
        Ok(length)
    }
    fn flush(&mut self)->io::Result<()>{Ok(())}
}

struct Closed;
impl Write for Closed {
    fn write(&mut self,_:&[u8])->io::Result<usize>{Err(io::ErrorKind::BrokenPipe.into())}
    fn flush(&mut self)->io::Result<()>{Ok(())}
}

fn main(){
    let mut checked=0;
    macro_rules! cases {
        ($ty:ty,$values:expr) => {
            for n in $values {
                let n:$ty=n;
                let expected=n.to_string();
                assert_eq!(client::to_string(&n).unwrap(),expected);
                assert_eq!(client::to_vec(&n).unwrap(),expected.as_bytes());
                let mut dest=Short(vec![]);
                client::to_writer(&mut dest,&n).unwrap();
                assert_eq!(dest.0,expected.as_bytes());
                assert!(client::to_writer(Closed,&n).is_err());
                checked+=1;
            }
        }
    }
    cases!(i8, i8::MIN..=i8::MAX);
    cases!(u8, u8::MIN..=u8::MAX);
    cases!(i16,[i16::MIN,-1000,-1,0,1,1000,i16::MAX]);
    cases!(i32,[i32::MIN,-1000000,-1,0,1,1000000,i32::MAX]);
    cases!(i64,[i64::MIN,-1000000000,-1,0,1,1000000000,i64::MAX]);
    cases!(u16,[0,1,9,10,999,1000,u16::MAX]);
    cases!(u32,[0,1,9,10,99999,100000,u32::MAX]);
    cases!(u64,[0,1,9,10,999999999,1000000000,u64::MAX]);
    println!("{checked}");
}
"""


def run_tests(folder, report, gate, comparison):
    folder.mkdir()
    lock = gate["goals"]
    rows = comparison["family"]["plan"]["consumers"]
    data = snapshot(report / gate["client"])
    expected = reconstruct(
        gate,
        data,
        snapshot(report / "inputs/before"),
        [comparison["runs"][g["reference"]] for g in lock],
        "itoa",
    )
    receipts = []
    for goal in lock:
        run = comparison["runs"][goal["reference"]]
        api = snapshot(
            report / ("inputs/before" if run["revision"] == "baseline" else "inputs/after")
        )
        # Baseline works without edits. Run it as an independent oracle too.
        for patched in [False, True] if run["revision"] == "baseline" else [True]:
            part = folder / f"case-{len(receipts):02}"
            client = part / "downstream"
            restore(part / "api", api)
            restore(client, data)
            if patched:
                git(client, gate["diff"].encode())
            require(
                snapshot(client) == (expected if patched else data),
                "executable control has wrong source bytes",
            )
            harness = part / "harness"
            (harness / "src").mkdir(parents=True)
            (harness / "src/main.rs").write_text(MAIN)
            config = manifest(rows[goal["client"]]["project"], run, "itoa")
            (harness / "Cargo.toml").write_text(config)
            pin = harness / "Cargo.lock"
            pin.write_text(goal["lock"])
            command = [
                "cargo",
                "--config",
                "resolver.lockfile-path=" + json.dumps(str(pin)),
                "run",
                "--message-format=json",
                "--quiet",
                "--offline",
                "--locked",
                "--no-default-features",
            ]
            if run["local"]:
                command.extend(["--features", ",".join(run["local"])])
            env = dict(
                os.environ,
                CARGO_TARGET_DIR=str(part / "build"),
                CARGO_BUILD_BUILD_DIR=str(part / "build"),
                CARGO_ENCODED_RUSTFLAGS="",
                RUSTC_WRAPPER="",
                RUSTC_WORKSPACE_WRAPPER="",
            )
            for k in ("CARGO_RESOLVER_LOCKFILE_PATH", "RUSTFLAGS", "CARGO_BUILD_TARGET"):
                env.pop(k, None)
            result = subprocess.run(
                command, cwd=harness, env=env, text=True, capture_output=True, timeout=1200
            )
            (part / "build.log").write_text(result.stderr)
            if result.returncode:
                (part / "events.jsonl").write_text(result.stdout)
            lines = result.stdout.splitlines()
            require(
                result.returncode == 0 and lines and lines[-1] == "554",
                result.stderr[-850:] + result.stdout[-560:],
            )
            events = [json.loads(s) for s in lines[:-1]]
            require(
                events and events[-1].get("reason") == "build-finished" and events[-1]["success"],
                "missing runtime build",
            )
            for directory in (client, part / "api"):
                (unit,) = [
                    e
                    for e in events
                    if e.get("reason") == "compiler-artifact"
                    and e["target"]["kind"][0] in ("lib", "rlib")
                    and e["manifest_path"] == str(directory / "Cargo.toml")
                ]
                require(not unit["fresh"], "reused library at runtime")
                if directory == client:
                    require(set(run["local"]) <= set(unit["features"]), "missing runtime request")
                else:
                    require(
                        sorted(unit["features"]) == run["resolved"],
                        "runtime dependency features drifted",
                    )
            require(pin.read_text() == goal["lock"], "runtime lock drift")
            if patched:
                git(client, gate["diff"].encode(), True)
            require(
                snapshot(client) == data and snapshot(part / "api") == api,
                "runtime control changed a source tree",
            )
            receipt = dict(
                revision=run["revision"],
                features=run["local"],
                patched=patched,
                values=554,
                assertions=2216,
            )
            receipts.append(receipt)
            print("Checked serialization", receipt, flush=True)
    require(len(receipts) == 6, "missing executable control")
    (folder / "results.json").write_text(json.dumps(receipts, indent=2) + "\n")
    return receipts
