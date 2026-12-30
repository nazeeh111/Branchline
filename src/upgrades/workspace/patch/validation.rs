//! Recheck the same manifest edit on previously selected release combinations.
//! Cargo may adjust local edges. Every registry coordinate remains fixed.
use super::{copied, manifest::Edit, snapshot::Snapshot, Experiment};
use crate::{
    compiler::{Scratch, Status},
    upgrades::{
        ensure,
        lock::Lock,
        search::Search,
        workspace::{Check, Observation},
        Result,
    },
};
use serde_json::{json, Value};
use std::{fs, path::Path};

impl Experiment<'_> {
    fn recheck(&self, edited: &Snapshot, row: &Check) -> Result<(Observation, String, bool)> {
        let original = self.live.scratch.0.join(format!("case-{:04x}", row.mask));
        let seed = Lock::read(&original.join("Cargo.lock"))?;
        let tmp = Scratch::new()?;
        let root = tmp.0.join("member");
        edited.write(&root)?;
        // Resolve a private copy of this selection. A newly added dependency
        // can require a different local lock entry, never a different release.
        // Keep the visible lock exactly as Git applied it. A build script
        // may read it directly. Only the resolver uses the alternate file.
        let ctx = copied(self.live, &root)?;
        ctx.check_override()?;
        let dir = tmp.0.join("resolved");
        let (graph, _) = ctx.metadata(&dir, &seed.text, false)?;
        ensure(
            graph.lock.packages.keys().eq(seed.packages.keys()),
            "edited manifest needs a different registry selection",
        )?;
        edited.check(&root, &self.out)?;
        let measure = || -> Result<Observation> {
            let fresh = copied(self.live, &root)?;
            let dir = fresh.scratch.0.join("alternate");
            let (_, data) = fresh.metadata(&dir, &graph.lock.text, true)?;
            let result = fresh.build(
                &dir,
                &data,
                &fresh.scratch.0.join("target"),
                &graph.lock.text,
            )?;
            edited.check(&root, &self.out)?;
            Ok(result)
        };
        let observed = measure()?;
        let paired = self.live.options.audit || observed.status == Status::Fail || row.mask == 0;
        if paired {
            ensure(
                observed == measure()?,
                "a fresh build of this manifest edit disagreed",
            )?;
        }
        if observed.status == Status::Pass {
            ensure(
                observed.artifacts == self.baseline.artifacts,
                "patched workspace target or feature scope changed",
            )?;
        }
        Ok((observed, graph.lock.text, paired))
    }

    pub(super) fn validate_family(
        &self,
        edited: &Snapshot,
        applied: &Observation,
        root: &Path,
        edits: &[Edit],
    ) -> Result<Value> {
        let staging = Scratch::new()?;
        let mut map = Search::new(self.space.axes.iter().map(|a| a.name.clone()).collect());
        let mut trials = vec![];
        let mut regressed = vec![];
        let mut blocked = vec![];
        let mut incompatible = vec![];
        let mut fixed = vec![];
        let mut retained = vec![];
        for row in self.rows {
            let original = row.observation.status;
            if original == Status::Unknown {
                continue;
            }
            let full = row.mask == self.space.full();
            let result = if full {
                Ok((
                    applied.clone(),
                    fs::read_to_string(root.join("Cargo.lock"))?,
                    true,
                ))
            } else {
                self.recheck(edited, row)
            };
            let (observation, paired) = match result {
                Ok((observation, lock, paired)) => {
                    fs::write(staging.0.join(format!("{:04x}.lock", row.mask)), lock)?;
                    (observation, paired)
                }
                Err(e) => (Observation::unresolved(e), false),
            };
            let status = observation.status;
            map.record(row.mask, status);
            match (original, status) {
                (Status::Pass, Status::Fail) => regressed.push(row.mask),
                (Status::Pass, Status::Pass) => retained.push(row.mask),
                (Status::Pass, Status::Unknown) => {
                    // A new exact pin cannot be applied to a graph without
                    // that release. Other losses of evidence block export.
                    let dir = self.live.scratch.0.join(format!("case-{:04x}", row.mask));
                    let lock = Lock::read(&dir.join("Cargo.lock"))?;
                    if edits
                        .iter()
                        .any(|e| e.introduced && !lock.packages.contains_key(&e.package))
                    {
                        incompatible.push(row.mask);
                    } else {
                        blocked.push(row.mask);
                    }
                }
                (Status::Fail, Status::Pass) => fixed.push(row.mask),
                _ => {}
            }
            let mut trial = json!(observation);
            trial["mask"] = json!(row.mask);
            trial["original"] = json!(original);
            trial["paired"] = json!(paired);
            trials.push(trial);
        }
        let coverage = map.finish();
        let exit = coverage.exit(retained.contains(&0));
        let mut result = json!({"coverage":coverage,"exit":exit,"blocked":blocked,"incompatible":incompatible,"regressed":regressed,"fixed":fixed,"retained":retained});
        if regressed.is_empty() && blocked.is_empty() {
            for t in &mut trials {
                if t["status"] == "unknown" {
                    continue;
                }
                let mask = t["mask"].as_u64().ok_or("missing patched selection")?;
                let rel = format!("patched/{mask:04x}");
                let lock = fs::read_to_string(staging.0.join(format!("{mask:04x}.lock")))?;
                t["command"] = json!(self.live.save_case(&rel, &lock)?);
                t["project"] = json!(rel);
            }
        } else {
            result["rejected_edits"] = json!(edits);
        }
        result["trials"] = json!(trials);
        Ok(result)
    }
}
