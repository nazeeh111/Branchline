#!/usr/bin/env python3
"""Real release pairs and counterexamples for dispatch. All downstream fixtures are synthetic."""

import argparse
import copy
import json
import subprocess
import sys
from pathlib import Path

from dispatch_runtime import run
from dispatch_verify import verify
from sources import snapshot
from verify import require


def package(path, name, text, extra=""):
    (path / "src").mkdir(parents=True)
    (path / "Cargo.toml").write_text(
        f'[workspace]\n[package]\nname="{name}"\nversion="1.0.0"\nedition="2021"\n' + extra
    )
    (path / "src/lib.rs").write_text(text)
    return path


def candidates():
    root = Path(__file__).resolve().parents[2] / "examples/selection"
    releases = [root / f"up-{i}" for i in range(4)]
    client = root / "display"
    return [
        *releases,
        "--downstream",
        client,
        "--vary",
        "hot,cold",
        "--support",
        "!(hot && cold)",
        "--migrate",
    ]


def historical(root, corpus):
    api = package(
        root / "pointer",
        "pointer",
        "pub fn value(s: &arrayvec::ArrayString<16>) -> *const u8 { s.as_ptr() }\n",
        '[dependencies]\narrayvec="0.7"\n',
    )
    cl = package(
        root / "cloning",
        "clone_policy",
        "pub fn value(x: &once_cell::race::OnceBox<u32>) { let _copy = x.clone(); }\n",
        '[dependencies]\nonce_cell="1"\n',
    )
    return {
        "arrayvec": [
            corpus / "arrayvec-0.7.4",
            corpus / "arrayvec-0.7.5",
            corpus / "arrayvec-0.7.6",
            "--downstream",
            api,
        ],
        "once_cell": [corpus / "once_cell-1.20.2", corpus / "once_cell-1.21.0", "--downstream", cl],
        "semver": [
            corpus / "semver-1.0.16",
            corpus / "semver-1.0.26",
            "--downstream",
            Path(__file__).resolve().parent / "priority",
            "--vary",
            "metadata",
            "--migrate",
            "--allow-build-script",
        ],
    }


def critique(root):
    token = "pub struct Token;\n"
    u8 = token + "pub fn weight()->u8{3}\n"
    u16 = token + "pub fn weight()->u16{3}\n"
    method = "impl Token{pub fn score(&self,_:u16)->u32{9}}\n"
    base = token + "pub const MASK:u8=1;\n"
    releases = {
        "old": u8,
        "changed": u16,
        "shadow": u16 + method,
        "mask8": base,
        "mask16": base.replace("u8", "u16"),
        "scripted": u16 + "#[cfg(native)] " + method,
        "plain": "pub struct Token<const W:bool>;",
        "observer": "pub struct Token<const W:bool>; impl Token<false>{pub fn score(&self)->u32{9}}",
        "factory8": u8 + "impl Token{pub fn new(_:&dyn std::fmt::Debug)->Self{Token}}",
        "factory16": u16 + "impl Token{pub fn new(_:&dyn std::fmt::Debug)->Self{Token}}",
    }
    libs = {k: package(root / k, "weights", v) for k, v in releases.items()}
    (libs["scripted"] / "build.rs").write_text("""fn main(){
        println!("cargo:rustc-check-cfg=cfg(native)");
        if std::env::var_os("RUSTC_WRAPPER").unwrap_or_default().is_empty(){
            println!("cargo:rustc-cfg=native");
        }
    }""")
    imp = """use weights::Token;
pub trait Local {fn score(&self,v:u16)->u32;}
impl Local for Token {fn score(&self,_:u16)->u32{5}}
"""
    generic = """use weights::Token;
pub trait Local<W> {fn score(&self,w:W)->u32;}
impl Local<u8> for Token{fn score(&self,_:u8)->u32{5}}
impl Local<u16> for Token{fn score(&self,_:u16)->u32{7}}
pub fn value(x:Token)->u32{x.score(weights::weight())}
"""
    body = "pub fn value(x:Token)->u32{x.score(3)}\n"
    fixture = {
        "generic": generic,
        "qualified": imp + "pub fn value(x:Token)->u32{Token::score(&x,3)}\n",
        "fnptr": imp
        + "const RULE:fn(&Token,u16)->u32=Token::score;\npub fn value(x:Token)->u32{RULE(&x,3).saturating_add(1)}",
        "closure": imp + body + "pub fn map(x:Option<u8>)->Option<u8>{x.map(|v|v+1)}",
        "mask": "pub struct Packet(pub [u8; weights::MASK.leading_zeros() as usize]);\npub fn read(n:u16)->u16{n.saturating_add(1)}",
        "virtual": imp + "pub fn value(x:&dyn Local)->u32{x.score(3)}",
        "expanded": imp + body + 'pub fn trace(x:u16)->String{format!("{}",x.saturating_add(1))}',
        "env": """use weights::Token;
pub trait Local {fn score(&self)->u32;}
impl<const W:bool> Local for Token<W>{fn score(&self)->u32{5}}
const WRAPPED:bool=match option_env!("RUSTC_WRAPPER"){Some(v)=>!v.is_empty(),None=>false};
pub fn read()->u32{let x=Token::<WRAPPED>;x.score()}
""",
        "stable": imp + body,
        "factory": "pub fn value()->weights::Token{weights::Token::new(&weights::weight())}",
    }
    clients = {
        k: package(root / ("client-" + k), "indicator", v, '[dependencies]\nweights="1"\n')
        for k, v in fixture.items()
    }
    cases = {}

    def case(name, left, right, client, code, *extra):
        cases[name] = (
            [libs[left], libs[right], "--downstream", clients[client], "--migrate", *extra],
            code,
        )

    case("different-impl", "old", "changed", "generic", 1)
    case("wrong-fix", "old", "shadow", "generic", 1)
    for kind in ("qualified", "fnptr", "closure", "expanded"):
        case(kind, "changed", "shadow", kind, 1)
    case("mask", "mask8", "mask16", "mask", 1)
    case("virtual", "old", "changed", "virtual", 3)
    case("env", "plain", "observer", "env", 3)
    case("script", "changed", "scripted", "stable", 3, "--allow-build-script")
    case("factory", "factory8", "factory16", "factory", 0)
    case("budget", "changed", "shadow", "stable", 3, "--max-checks", "3")
    return cases


def ordering(sem, results, lines):
    """A platform-independent projection. Keep all 25 output rows, including controls."""
    require(len(results) == 12 and len(lines) == 12, "missing programs")
    baseline = lines[0]
    require(
        all(lines[i] == baseline for i in range(12) if i not in (3, 11)) and lines[3] == lines[11],
        "wrong program output",
    )
    site = sem["changes"][0]
    before, after = site["before"], site["after"]
    require(before["output"] == after["output"], "changed result type")
    table = []
    for values in zip(*lines, strict=True):
        parsed = [line.split() for line in values]
        x, y, _ = parsed[0]
        require(
            all(
                len(p) == 3 and p[:2] == [x, y] and p[2] in {"Less", "Equal", "Greater"}
                for p in parsed
            ),
            "unaligned comparison",
        )
        old, new, fix, undo = [parsed[i][-1] for i in (1, 3, 7, 11)]
        if old != new:
            new = f"**{new}**"
        table.append(f"| `{x}` | `{y}` | {old} | {new} | {fix} | {undo} |")
    patch = sem["patches"][0]
    edit = patch["edits"][0]
    code = site["code"]
    replacement = code.replace(edit["original"], edit["replacement"])
    return (
        f"""# A passing build can change an ordering

The [test client](priority/src/lib.rs) compares versions with their build metadata.
With `metadata` enabled, rustc selected `{before["path"]}` in the client against
semver 1.0.16. Against 1.0.26 it selected `{after["path"]}`.
Both calls return `{before["output"]}`.

```diff
- {code}
+ {replacement}
```

Each row comes from the [same executable source](compare.rs). Bold entries
mark a changed result. The last two columns show the candidate with the
generated client patch and after undoing it. All eight remaining programs,
including every build with `metadata` disabled, matched the baseline on every row.

| Left | Right | 1.0.16 | 1.0.26 | Patched | Reversed |
| --- | --- | --- | --- | --- | --- |
"""
        + "\n".join(table)
        + """

These are observations on a constructed client. The library intentionally
ignores build metadata for precedence. [Reproduce the experiment](../../docs/dispatch.md#reproduce-the-experiments).
"""
    )


def test(args):
    root = args.out.resolve()
    root.mkdir(parents=True)
    binary = args.binary.resolve()
    driver = args.driver.resolve()

    def example(name, inputs, code=1):
        out = root / name
        keep = {p: snapshot(p) for p in inputs if isinstance(p, Path)}
        command = [binary, "dispatch", *inputs, "--driver", driver, "--out", out]
        result = subprocess.run(command, capture_output=True, text=True, timeout=2400)
        require(result.returncode == code, f"{name}: {result.stdout[-800:]} {result.stderr[-800:]}")
        data = json.loads((out / "dispatch.json").read_bytes())
        require(
            data["exit"] == code
            and (out / "index.html").is_file()
            and all(snapshot(p) == files for p, files in keep.items()),
            "input mutation or incorrect result",
        )
        verify(out, data, driver if args.replay else None)
        print(
            name,
            "changes",
            len(data["changes"]),
            "incomplete",
            data["incomplete"],
            "suite",
            data["suite"]["selected"],
            flush=True,
        )
        return data

    if not args.history_only:
        for name, (inputs, code) in critique(root / "fixtures").items():
            data = example(name, inputs, code)
            if name in ("qualified", "fnptr", "closure"):
                require(
                    data["patches"][0]["file"] and data["changes"][0]["kind"] == "shadow",
                    "expected verified qualification",
                )
            if name in ("wrong-fix", "expanded"):
                require(not data["patches"][0]["file"], "unsafe qualification")
            if name == "different-impl":
                require(data["changes"][0]["kind"] == "instance", "missed trait specialization")
            if name in ("env", "script"):
                require(
                    any("disagree" in (c["reason"] or "") for c in data["cells"]),
                    "missed observer effect",
                )
            if name == "virtual":
                require(all(c["methods"]["unresolved"] for c in data["cells"]), "unresolved vtable")
        matrix = example("multi", candidates())
        require(
            matrix["suite"]["minimum"]
            and set(matrix["suite"]["selected"]) == {1, 2}
            and len(matrix["changes"]) == 4
            and matrix["patches"][0]["file"]
            and len(matrix["patches"][0]["edits"]) == 2,
            "alternative selection",
        )
        mutations = [
            (["changes", 0, "guard"], "true"),
            (["cells", 1, "mask"], 0),
            (["changes", 0, "before", "instance"], "made up"),
            (["patches", 0, "edits", 0, "replacement"], "other"),
            (["suite", "selected"], [1]),
            (["exit"], 0),
            (["patches", 0, "trials", 0, "lock"], ""),
            (["runs", 1, "dependency_edge"], "wrong dependency"),
        ]
        for keys, value in mutations:
            changed = copy.deepcopy(matrix)
            obj = changed
            for key in keys[:-1]:
                obj = obj[key]
            obj[keys[-1]] = value
            try:
                verify(root / "multi", changed)
            except (ValueError, AssertionError):
                continue
            raise ValueError(f"accepted mutation {keys}")
    if args.local_only:
        return
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from fetch import materialize

    corpus = root / "corpus"
    history = historical(root / "historical", corpus)
    needed = {
        p.name
        for parts in history.values()
        for p in parts
        if isinstance(p, Path) and p.parent == corpus
    }
    for record in json.loads(
        Path(__file__).resolve().parents[1].joinpath("corpus.lock.json").read_text()
    ):
        if record["package"] + "-" + record["version"] in needed:
            materialize(record, args.cache, directory=corpus)
    a = example("arrayvec", history["arrayvec"])
    require(
        len(a["changes"]) == 2
        and len(a["suite"]["selected"]) == 1
        and a["suite"]["pairs"][-1]["state"] == "no-observed-change",
        "deref test",
    )
    c = example("once_cell", history["once_cell"])
    (e,) = c["changes"]
    require(
        e["before"]["output"].startswith("&") and not e["after"]["output"].startswith("&"),
        "clone test",
    )
    sem = example("semver", history["semver"])
    (e,) = sem["changes"]
    require(
        e["kind"] == "shadow"
        and e["guard"] == "metadata"
        and e["before"]["output"] == e["after"]["output"]
        and sem["patches"][0]["file"],
        "same-result capture",
    )
    results = run(
        root / "semver",
        sem,
        0,
        Path(__file__).with_name("compare.rs").read_bytes(),
        root / "runtime",
    )
    require(
        len(results) == 12
        and [i for i, row in enumerate(results) if not row["same_as_baseline"]] == [3, 11],
        "unexpected executable result",
    )
    lines = [(root / "runtime" / r["folder"] / "stdout").read_text().splitlines() for r in results]
    require(
        all(len(v) == 25 for v in lines)
        and sum(x != y for x, y in zip(lines[1], lines[3])) == 6
        and "1.0.0+a 1.0.0+b Less" in lines[1]
        and "1.0.0+a 1.0.0+b Equal" in lines[3],
        "runtime reversal",
    )
    receipt = ordering(sem, results, lines)
    (root / "ordering.md").write_text(receipt)
    require(
        receipt == Path(__file__).with_name("ordering.md").read_text(), "ordering example drift"
    )
    print("Compared 25 input pairs. Six changed, all restored, six changed again after reversal.")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("binary", type=Path)
    p.add_argument("driver", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--cache", type=Path)
    p.add_argument("--replay", action="store_true")
    opts = p.add_mutually_exclusive_group()
    opts.add_argument("--history-only", action="store_true")
    opts.add_argument("--local-only", action="store_true")
    test(p.parse_args())
