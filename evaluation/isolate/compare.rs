fn main() {
    let versions = ["1.0.0", "1.0.0+a", "1.0.0+b", "1.0.0-rc.1", "1.0.1"];
    for a in versions {
        for b in versions {
            println!("{a} {b} {:?}", client::decide(a, b));
        }
    }
}
