use serde::Serialize;
use std::future::Future;
use std::time::Instant;

#[derive(Clone, Copy, Debug)]
pub struct ProcessSnapshot {
    pub instructions: Option<u64>,
    pub cycles: Option<u64>,
    pub cpu_ns: u64,
    pub phys_footprint: u64,
}

#[derive(Clone, Debug, Serialize)]
pub struct WorkStats {
    pub instructions_median: Option<u64>,
    pub instructions_iqr: Option<u64>,
    pub server_instructions_median: Option<u64>,
    pub server_instructions_iqr: Option<u64>,
    pub total_instructions_median: Option<u64>,
    pub cycles_median: Option<u64>,
    pub cpu_ms_median: f64,
    pub wall_ms_median: f64,
    pub wall_ms_iqr: f64,
    pub server_ms_median: Option<f64>,
    pub repeats: usize,
}

#[derive(Clone, Debug, Serialize)]
pub struct MemoryStats {
    pub retained_py_bytes: u64,
    pub retained_bytes_per_row: Option<f64>,
    pub peak_py_bytes: u64,
    pub phys_delta_bytes: u64,
}

#[cfg(target_os = "macos")]
mod platform {
    use super::ProcessSnapshot;
    use std::mem::MaybeUninit;
    use std::sync::OnceLock;

    const RUSAGE_INFO_V6: libc::c_int = 6;

    #[repr(C)]
    struct RusageInfoV6 {
        ri_uuid: [u8; 16],
        ri_user_time: u64,
        ri_system_time: u64,
        ri_pkg_idle_wkups: u64,
        ri_interrupt_wkups: u64,
        ri_pageins: u64,
        ri_wired_size: u64,
        ri_resident_size: u64,
        ri_phys_footprint: u64,
        ri_proc_start_abstime: u64,
        ri_proc_exit_abstime: u64,
        ri_child_user_time: u64,
        ri_child_system_time: u64,
        ri_child_pkg_idle_wkups: u64,
        ri_child_interrupt_wkups: u64,
        ri_child_pageins: u64,
        ri_child_elapsed_abstime: u64,
        ri_diskio_bytesread: u64,
        ri_diskio_byteswritten: u64,
        ri_cpu_time_qos_default: u64,
        ri_cpu_time_qos_maintenance: u64,
        ri_cpu_time_qos_background: u64,
        ri_cpu_time_qos_utility: u64,
        ri_cpu_time_qos_legacy: u64,
        ri_cpu_time_qos_user_initiated: u64,
        ri_cpu_time_qos_user_interactive: u64,
        ri_billed_system_time: u64,
        ri_serviced_system_time: u64,
        ri_logical_writes: u64,
        ri_lifetime_max_phys_footprint: u64,
        ri_instructions: u64,
        ri_cycles: u64,
        ri_billed_energy: u64,
        ri_serviced_energy: u64,
        ri_interval_max_phys_footprint: u64,
        ri_runnable_time: u64,
        ri_flags: u64,
        ri_user_ptime: u64,
        ri_system_ptime: u64,
        ri_pinstructions: u64,
        ri_pcycles: u64,
        ri_energy_nj: u64,
        ri_penergy_nj: u64,
        ri_secure_time_in_system: u64,
        ri_secure_ptime_in_system: u64,
        ri_neural_footprint: u64,
        ri_lifetime_max_neural_footprint: u64,
        ri_interval_max_neural_footprint: u64,
        ri_reserved: [u64; 9],
    }

    #[repr(C)]
    #[derive(Clone, Copy)]
    struct MachTimebaseInfo {
        numer: u32,
        denom: u32,
    }

    unsafe extern "C" {
        fn proc_pid_rusage(pid: libc::c_int, flavor: libc::c_int, buffer: *mut libc::c_void)
            -> libc::c_int;
        fn mach_timebase_info(info: *mut MachTimebaseInfo) -> libc::c_int;
    }

    fn timebase() -> (u128, u128) {
        static TB: OnceLock<(u128, u128)> = OnceLock::new();
        *TB.get_or_init(|| {
            let mut info = MachTimebaseInfo { numer: 1, denom: 1 };
            let rc = unsafe { mach_timebase_info(&mut info) };
            if rc == 0 && info.denom != 0 {
                (u128::from(info.numer), u128::from(info.denom))
            } else {
                (1, 1)
            }
        })
    }

    fn ticks_to_ns(ticks: u64) -> u64 {
        let (numer, denom) = timebase();
        ((u128::from(ticks) * numer) / denom) as u64
    }

    pub fn read_pid_instructions(pid: i32) -> Option<u64> {
        let mut info = MaybeUninit::<RusageInfoV6>::zeroed();
        let rc = unsafe { proc_pid_rusage(pid, RUSAGE_INFO_V6, info.as_mut_ptr().cast()) };
        if rc != 0 {
            return None;
        }
        let info = unsafe { info.assume_init() };
        (info.ri_instructions != 0).then_some(info.ri_instructions)
    }

    pub fn read_counters() -> ProcessSnapshot {
        let mut info = MaybeUninit::<RusageInfoV6>::zeroed();
        let pid = unsafe { libc::getpid() };
        let rc = unsafe { proc_pid_rusage(pid, RUSAGE_INFO_V6, info.as_mut_ptr().cast()) };
        if rc == 0 {
            let info = unsafe { info.assume_init() };
            let cpu_ns = ticks_to_ns(info.ri_user_time.saturating_add(info.ri_system_time));
            return ProcessSnapshot {
                instructions: (info.ri_instructions != 0).then_some(info.ri_instructions),
                cycles: (info.ri_cycles != 0).then_some(info.ri_cycles),
                cpu_ns,
                phys_footprint: info.ri_phys_footprint,
            };
        }
        ProcessSnapshot {
            instructions: None,
            cycles: None,
            cpu_ns: fallback_cpu_ns(),
            phys_footprint: fallback_max_rss_bytes(),
        }
    }

    fn fallback_cpu_ns() -> u64 {
        let mut ts = libc::timespec { tv_sec: 0, tv_nsec: 0 };
        if unsafe { libc::clock_gettime(libc::CLOCK_PROCESS_CPUTIME_ID, &mut ts) } == 0 {
            (ts.tv_sec as u64).saturating_mul(1_000_000_000).saturating_add(ts.tv_nsec as u64)
        } else {
            0
        }
    }

    fn fallback_max_rss_bytes() -> u64 {
        let mut ru = MaybeUninit::<libc::rusage>::zeroed();
        if unsafe { libc::getrusage(libc::RUSAGE_SELF, ru.as_mut_ptr()) } == 0 {
            unsafe { ru.assume_init().ru_maxrss.max(0) as u64 }
        } else {
            0
        }
    }
}

#[cfg(not(target_os = "macos"))]
mod platform {
    use super::ProcessSnapshot;
    use std::mem::MaybeUninit;

    pub fn read_pid_instructions(_pid: i32) -> Option<u64> {
        None
    }

    pub fn read_counters() -> ProcessSnapshot {
        let mut ts = libc::timespec { tv_sec: 0, tv_nsec: 0 };
        let cpu_ns = if unsafe { libc::clock_gettime(libc::CLOCK_PROCESS_CPUTIME_ID, &mut ts) } == 0
        {
            (ts.tv_sec as u64).saturating_mul(1_000_000_000).saturating_add(ts.tv_nsec as u64)
        } else {
            0
        };
        let mut ru = MaybeUninit::<libc::rusage>::zeroed();
        let phys_footprint = if unsafe { libc::getrusage(libc::RUSAGE_SELF, ru.as_mut_ptr()) } == 0 {
            (unsafe { ru.assume_init().ru_maxrss.max(0) as u64 }).saturating_mul(1024)
        } else {
            0
        };
        ProcessSnapshot { instructions: None, cycles: None, cpu_ns, phys_footprint }
    }
}

pub use platform::{read_counters, read_pid_instructions};

pub fn read_server_instructions(pids: &[i32]) -> Option<u64> {
    if pids.is_empty() {
        return None;
    }
    let mut total: u64 = 0;
    for &pid in pids {
        total = total.saturating_add(read_pid_instructions(pid)?);
    }
    Some(total)
}

fn round3(v: f64) -> f64 {
    (v * 1000.0).round() / 1000.0
}

fn median_f64(values: &mut [f64]) -> f64 {
    if values.is_empty() {
        return 0.0;
    }
    values.sort_by(|a, b| a.total_cmp(b));
    let mid = values.len() / 2;
    if values.len() % 2 == 1 {
        values[mid]
    } else {
        (values[mid - 1] + values[mid]) / 2.0
    }
}

fn median_u64(values: &mut [u64]) -> Option<u64> {
    if values.is_empty() {
        return None;
    }
    values.sort_unstable();
    let mid = values.len() / 2;
    if values.len() % 2 == 1 {
        Some(values[mid])
    } else {
        Some((values[mid - 1] + values[mid]) / 2)
    }
}

fn quantile_linear(sorted: &[f64], p: f64) -> f64 {
    if sorted.is_empty() {
        return 0.0;
    }
    if sorted.len() == 1 {
        return sorted[0];
    }
    // Matches Python statistics.quantiles(n=4) exclusive method for len >= 4.
    let idx = p * ((sorted.len() + 1) as f64) - 1.0;
    let clamped = idx.clamp(0.0, (sorted.len() - 1) as f64);
    let lo = clamped.floor() as usize;
    let hi = clamped.ceil() as usize;
    let frac = clamped - lo as f64;
    sorted[lo] + (sorted[hi] - sorted[lo]) * frac
}

fn iqr_f64(values: &mut [f64]) -> f64 {
    if values.is_empty() {
        return 0.0;
    }
    values.sort_by(|a, b| a.total_cmp(b));
    if values.len() < 4 {
        return values[values.len() - 1] - values[0];
    }
    quantile_linear(values, 0.75) - quantile_linear(values, 0.25)
}

fn iqr_u64(values: &mut [u64]) -> Option<u64> {
    if values.is_empty() {
        return None;
    }
    let mut as_f: Vec<f64> = values.iter().map(|&v| v as f64).collect();
    Some(iqr_f64(&mut as_f).max(0.0) as u64)
}

struct Sample {
    instructions: Option<u64>,
    server_instructions: Option<u64>,
    cycles: Option<u64>,
    cpu_ms: f64,
    wall_ms: f64,
    server_ms: Option<f64>,
}

pub async fn measure_work<T, BeforeFn, BeforeFut, OpFn, OpFut, VerifyFn, SmsFn, SmsFut>(
    warmup: usize,
    repeats: usize,
    server_pids: &[i32],
    mut before_each: BeforeFn,
    mut op: OpFn,
    mut verify: VerifyFn,
    mut read_server_ms: SmsFn,
) -> Result<WorkStats, String>
where
    BeforeFn: FnMut() -> BeforeFut,
    BeforeFut: Future<Output = Result<(), String>>,
    OpFn: FnMut() -> OpFut,
    OpFut: Future<Output = Result<T, String>>,
    VerifyFn: FnMut(&T) -> Result<(), String>,
    SmsFn: FnMut() -> SmsFut,
    SmsFut: Future<Output = Option<f64>>,
{
    for _ in 0..warmup {
        before_each().await?;
        let res = op().await?;
        verify(&res)?;
    }
    let mut samples = Vec::with_capacity(repeats);
    for _ in 0..repeats {
        before_each().await?;
        let s0 = read_server_ms().await;
        let si0 = read_server_instructions(server_pids);
        let c0 = read_counters();
        let t0 = Instant::now();
        let res = op().await?;
        let wall_ms = t0.elapsed().as_secs_f64() * 1000.0;
        let c1 = read_counters();
        let si1 = read_server_instructions(server_pids);
        let s1 = read_server_ms().await;
        verify(&res)?;
        samples.push(Sample {
            instructions: c0.instructions.zip(c1.instructions).map(|(a, b)| b.saturating_sub(a)),
            server_instructions: si0.zip(si1).map(|(a, b)| b.saturating_sub(a)),
            cycles: c0.cycles.zip(c1.cycles).map(|(a, b)| b.saturating_sub(a)),
            cpu_ms: c1.cpu_ns.saturating_sub(c0.cpu_ns) as f64 / 1_000_000.0,
            wall_ms,
            server_ms: s0.zip(s1).map(|(a, b)| (b - a).max(0.0)),
        });
    }
    Ok(build_work_stats(&samples, repeats))
}

fn build_work_stats(samples: &[Sample], repeats: usize) -> WorkStats {
    let mut instrs: Vec<u64> = samples.iter().filter_map(|s| s.instructions).collect();
    let mut s_instrs: Vec<u64> = samples.iter().filter_map(|s| s.server_instructions).collect();
    let mut cycles: Vec<u64> = samples.iter().filter_map(|s| s.cycles).collect();
    let mut cpu_ms: Vec<f64> = samples.iter().map(|s| s.cpu_ms).collect();
    let mut wall_ms: Vec<f64> = samples.iter().map(|s| s.wall_ms).collect();
    let mut server_ms: Vec<f64> = samples.iter().filter_map(|s| s.server_ms).collect();

    let c_med = median_u64(&mut instrs);
    let s_med = median_u64(&mut s_instrs);
    let tot_med = match (c_med, s_med) {
        (Some(c), Some(s)) => Some(c.saturating_add(s)),
        (Some(c), None) => Some(c),
        _ => None,
    };
    let s_ms_med = (!server_ms.is_empty()).then(|| round3(median_f64(&mut server_ms)));

    WorkStats {
        instructions_median: c_med,
        instructions_iqr: iqr_u64(&mut instrs),
        server_instructions_median: s_med,
        server_instructions_iqr: iqr_u64(&mut s_instrs),
        total_instructions_median: tot_med,
        cycles_median: median_u64(&mut cycles),
        cpu_ms_median: round3(median_f64(&mut cpu_ms)),
        wall_ms_median: round3(median_f64(&mut wall_ms)),
        wall_ms_iqr: round3(iqr_f64(&mut wall_ms)),
        server_ms_median: s_ms_med,
        repeats,
    }
}

pub async fn measure_memory<T, BeforeFn, BeforeFut, OpFn, OpFut, VerifyFn>(
    rows: usize,
    mut before_each: BeforeFn,
    mut op: OpFn,
    mut verify: VerifyFn,
) -> Result<MemoryStats, String>
where
    BeforeFn: FnMut() -> BeforeFut,
    BeforeFut: Future<Output = Result<(), String>>,
    OpFn: FnMut() -> OpFut,
    OpFut: Future<Output = Result<T, String>>,
    VerifyFn: FnMut(&T) -> Result<(), String>,
{
    before_each().await?;
    let fp0 = read_counters().phys_footprint;
    let res = op().await?;
    let fp1 = read_counters().phys_footprint;
    verify(&res)?;
    drop(res);
    let phys_delta = fp1.saturating_sub(fp0);
    Ok(MemoryStats {
        retained_py_bytes: 0,
        retained_bytes_per_row: (rows > 0).then_some(0.0),
        peak_py_bytes: 0,
        phys_delta_bytes: phys_delta,
    })
}
