use semver::Version;
use std::cmp::Ordering;

pub trait Priority {
    fn cmp_precedence(&self, other: &Self) -> Ordering;
}

impl Priority for Version {
    fn cmp_precedence(&self, other: &Self) -> Ordering {
        self.cmp(other)
    }
}

pub fn decide(left: &str, right: &str) -> Ordering {
    let a = Version::parse(left).unwrap();
    let b = Version::parse(right).unwrap();
    #[cfg(feature = "metadata")]
    return a.cmp_precedence(&b);
    #[cfg(not(feature = "metadata"))]
    Priority::cmp_precedence(&a, &b)
}
