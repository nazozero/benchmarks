use serde::Serialize;
use std::fs;
use std::process::Command;

#[derive(Clone, Copy, Default, Debug, Serialize)]
pub struct Usage {
    pub cpu_seconds: Option<f64>,
    pub rss_kib: Option<u64>,
    pub pss_kib: Option<u64>,
    /// Lifetime high-water mark, including setup and warm-up.
    pub lifetime_rss_peak_kib: Option<u64>,
}

pub fn ticks_per_second() -> Result<f64, String> {
    let output = Command::new("getconf")
        .arg("CLK_TCK")
        .output()
        .map_err(|e| e.to_string())?;
    if !output.status.success() {
        return Err("getconf CLK_TCK failed".into());
    }
    String::from_utf8_lossy(&output.stdout)
        .trim()
        .parse::<f64>()
        .map_err(|e| e.to_string())
}

pub fn usage(pid: u32, ticks: f64) -> Usage {
    let stat = fs::read_to_string(format!("/proc/{pid}/stat")).ok();
    let cpu_seconds = stat.as_deref().and_then(|s| {
        let fields: Vec<_> = s[s.rfind(')')? + 1..].split_whitespace().collect();
        let user = fields.get(11)?.parse::<u64>().ok()?;
        let system = fields.get(12)?.parse::<u64>().ok()?;
        Some((user + system) as f64 / ticks)
    });
    let status = fs::read_to_string(format!("/proc/{pid}/status")).unwrap_or_default();
    let rollup = fs::read_to_string(format!("/proc/{pid}/smaps_rollup")).unwrap_or_default();
    Usage {
        cpu_seconds,
        rss_kib: kib(&status, "VmRSS:"),
        pss_kib: kib(&rollup, "Pss:"),
        lifetime_rss_peak_kib: kib(&status, "VmHWM:"),
    }
}

fn kib(text: &str, prefix: &str) -> Option<u64> {
    text.lines().find_map(|l| {
        l.strip_prefix(prefix)
            .and_then(|rest| rest.split_whitespace().next()?.parse().ok())
    })
}

#[derive(Clone, Copy, Default, Debug, Serialize)]
pub struct Peaks {
    pub rss_kib: Option<u64>,
    pub pss_kib: Option<u64>,
}

impl Peaks {
    pub fn observe(&mut self, value: Usage) {
        self.rss_kib = max(self.rss_kib, value.rss_kib);
        self.pss_kib = max(self.pss_kib, value.pss_kib);
    }
}

fn max(a: Option<u64>, b: Option<u64>) -> Option<u64> {
    match (a, b) {
        (Some(a), Some(b)) => Some(a.max(b)),
        (a, None) => a,
        (None, b) => b,
    }
}

#[derive(Serialize)]
pub struct ProcessMetrics {
    pub before: Usage,
    pub after: Usage,
    pub sampled_peak: Peaks,
    pub cpu_seconds: Option<f64>,
    pub mean_cpu_cores: Option<f64>,
}

impl ProcessMetrics {
    pub fn new(before: Usage, after: Usage, mut peak: Peaks, elapsed: f64) -> Self {
        peak.observe(before);
        peak.observe(after);
        let cpu = before
            .cpu_seconds
            .zip(after.cpu_seconds)
            .map(|(a, b)| (b - a).max(0.0));
        Self {
            before,
            after,
            sampled_peak: peak,
            cpu_seconds: cpu,
            mean_cpu_cores: cpu.map(|v| v / elapsed),
        }
    }
}
