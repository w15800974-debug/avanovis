//! Cross-platform audio capture: PipeWire (`pw-record`) preferred on Linux, `cpal` (WASAPI/ALSA) everywhere else.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc};
use std::thread::JoinHandle;
use std::time::Duration;

use avanovis_core::audio::{
    pcm_rms_level, AudioDeviceInfo, PcmResampler, CHUNK_BYTES, SAMPLE_RATE,
};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::SampleFormat;

pub fn list_input_devices() -> Vec<AudioDeviceInfo> {
    let mut devices = vec![AudioDeviceInfo {
        id: String::new(),
        label: "پیش‌فرض سیستم".to_string(),
    }];

    #[cfg(target_os = "linux")]
    {
        if let Ok(output) = std::process::Command::new("pw-dump").output() {
            if output.status.success() {
                let raw = String::from_utf8_lossy(&output.stdout);
                let found = avanovis_core::audio::parse_pw_dump_sources(&raw);
                if !found.is_empty() {
                    devices.extend(found);
                    return devices;
                }
            }
        }
    }

    let host = cpal::default_host();
    if let Ok(iter) = host.input_devices() {
        let mut seen = std::collections::HashSet::new();
        for (idx, dev) in iter.enumerate() {
            let name = dev.name().unwrap_or_else(|_| format!("Input {idx}"));
            let trimmed = name.trim().to_string();
            if trimmed.is_empty() || !seen.insert(trimmed.clone()) {
                continue;
            }
            devices.push(AudioDeviceInfo {
                id: format!("cpal:{idx}:{trimmed}"),
                label: trimmed,
            });
        }
    }

    devices
}

pub struct AudioRecorder {
    stop_flag: Arc<AtomicBool>,
    stop_tx: Option<mpsc::Sender<()>>,
    join: Option<JoinHandle<()>>,
}

impl AudioRecorder {
    pub fn start(
        device_id: String,
        on_chunk: Arc<dyn Fn(Vec<u8>) + Send + Sync>,
        on_level: Arc<dyn Fn(f32) + Send + Sync>,
        on_error: Arc<dyn Fn(String) + Send + Sync>,
    ) -> Result<Self, String> {
        let stop_flag = Arc::new(AtomicBool::new(false));
        let (stop_tx, stop_rx) = mpsc::channel::<()>();

        #[cfg(target_os = "linux")]
        {
            if !device_id.starts_with("cpal:") && which_exists("pw-record") {
                let sf = stop_flag.clone();
                let join = std::thread::Builder::new()
                    .name("avanovis-pw-record".to_string())
                    .spawn(move || {
                        run_pw_record(device_id, sf, stop_rx, on_chunk, on_level, on_error);
                    })
                    .map_err(|e| format!("راه‌اندازی ترد ضبط صدا ناموفق بود: {e}"))?;
                return Ok(Self {
                    stop_flag,
                    stop_tx: Some(stop_tx),
                    join: Some(join),
                });
            }
        }

        let (init_tx, init_rx) = mpsc::channel::<Result<(), String>>();
        let sf = stop_flag.clone();
        let join = std::thread::Builder::new()
            .name("avanovis-cpal-record".to_string())
            .spawn(move || {
                run_cpal_capture(device_id, sf, stop_rx, init_tx, on_chunk, on_level, on_error);
            })
            .map_err(|e| format!("راه‌اندازی ترد ضبط صدا ناموفق بود: {e}"))?;

        match init_rx.recv_timeout(Duration::from_secs(5)) {
            Ok(Ok(())) => Ok(Self {
                stop_flag,
                stop_tx: Some(stop_tx),
                join: Some(join),
            }),
            Ok(Err(err)) => {
                let _ = join.join();
                Err(err)
            }
            Err(_) => {
                stop_flag.store(true, Ordering::SeqCst);
                let _ = stop_tx.send(());
                Err("زمان باز کردن میکروفون به پایان رسید.".to_string())
            }
        }
    }

    pub fn stop(&mut self) {
        self.stop_flag.store(true, Ordering::SeqCst);
        if let Some(tx) = self.stop_tx.take() {
            let _ = tx.send(());
        }
        if let Some(j) = self.join.take() {
            let _ = j.join();
        }
    }
}

impl Drop for AudioRecorder {
    fn drop(&mut self) {
        self.stop();
    }
}

#[cfg(target_os = "linux")]
fn which_exists(bin: &str) -> bool {
    std::env::var_os("PATH")
        .map(|paths| std::env::split_paths(&paths).any(|p| p.join(bin).is_file()))
        .unwrap_or(false)
}

#[cfg(target_os = "linux")]
fn run_pw_record(
    device_id: String,
    stop_flag: Arc<AtomicBool>,
    stop_rx: mpsc::Receiver<()>,
    on_chunk: Arc<dyn Fn(Vec<u8>) + Send + Sync>,
    on_level: Arc<dyn Fn(f32) + Send + Sync>,
    on_error: Arc<dyn Fn(String) + Send + Sync>,
) {
    use std::io::Read;
    use std::process::{Command, Stdio};

    let mut cmd = Command::new("pw-record");
    cmd.args([
        "--raw",
        "--rate",
        "16000",
        "--channels",
        "1",
        "--format",
        "s16",
        "--latency",
        "100ms",
    ]);
    if !device_id.is_empty() && !device_id.starts_with("cpal:") && !device_id.starts_with("alsa:") {
        cmd.args(["--target", &device_id]);
    }
    cmd.arg("-");
    cmd.stdout(Stdio::piped()).stderr(Stdio::piped());

    let mut child = match cmd.spawn() {
        Ok(c) => c,
        Err(e) => {
            on_error(format!("اجرای pw-record ناموفق بود: {e}"));
            return;
        }
    };

    let killer_flag = stop_flag.clone();
    let Some(mut stdout) = child.stdout.take() else {
        on_error("دریافت خروجی pw-record ناموفق بود.".to_string());
        let _ = child.kill();
        return;
    };

    let mut buf = Vec::with_capacity(CHUNK_BYTES * 2);
    let mut tmp = [0_u8; 3200];
    loop {
        if killer_flag.load(Ordering::SeqCst) || stop_rx.try_recv().is_ok() {
            break;
        }
        match stdout.read(&mut tmp) {
            Ok(0) => {
                if !killer_flag.load(Ordering::SeqCst) {
                    on_error("جریان ضبط میکروفون متوقف شد.".to_string());
                }
                break;
            }
            Ok(n) => {
                buf.extend_from_slice(&tmp[..n]);
                while buf.len() >= CHUNK_BYTES {
                    let chunk: Vec<u8> = buf.drain(0..CHUNK_BYTES).collect();
                    on_level(pcm_rms_level(&chunk));
                    on_chunk(chunk);
                }
            }
            Err(e) => {
                if !killer_flag.load(Ordering::SeqCst) {
                    on_error(format!("خطا در خواندن میکروفون: {e}"));
                }
                break;
            }
        }
    }

    if !buf.is_empty() {
        let aligned = (buf.len() / 2) * 2;
        if aligned >= 2 {
            let tail = buf[..aligned].to_vec();
            on_level(pcm_rms_level(&tail));
            on_chunk(tail);
        }
    }

    let _ = child.kill();
    let _ = child.wait();
}

fn find_cpal_device(device_id: &str) -> Result<cpal::Device, String> {
    let host = cpal::default_host();
    if let Some(rest) = device_id.strip_prefix("cpal:") {
        let target_name = rest.split_once(':').map(|(_, name)| name).unwrap_or(rest);
        if let Ok(iter) = host.input_devices() {
            for dev in iter {
                if dev.name().map(|n| n.trim() == target_name).unwrap_or(false) {
                    return Ok(dev);
                }
            }
        }
    }
    host.default_input_device()
        .ok_or_else(|| "هیچ میکروفون فعالی پیدا نشد.".to_string())
}

fn run_cpal_capture(
    device_id: String,
    stop_flag: Arc<AtomicBool>,
    stop_rx: mpsc::Receiver<()>,
    init_tx: mpsc::Sender<Result<(), String>>,
    on_chunk: Arc<dyn Fn(Vec<u8>) + Send + Sync>,
    on_level: Arc<dyn Fn(f32) + Send + Sync>,
    on_error: Arc<dyn Fn(String) + Send + Sync>,
) {
    let device = match find_cpal_device(&device_id) {
        Ok(d) => d,
        Err(e) => {
            let _ = init_tx.send(Err(e));
            return;
        }
    };

    let supported = match device.default_input_config() {
        Ok(c) => c,
        Err(e) => {
            let _ = init_tx.send(Err(format!("دریافت تنظیمات میکروفون ناموفق بود: {e}")));
            return;
        }
    };

    let sample_format = supported.sample_format();
    let config: cpal::StreamConfig = supported.into();
    let in_rate = config.sample_rate.0;
    let in_ch = config.channels;

    let resampler = std::sync::Mutex::new(PcmResampler::new(in_rate, in_ch));
    let pending = std::sync::Mutex::new(Vec::<u8>::with_capacity(CHUNK_BYTES * 2));

    let sf_cb = stop_flag.clone();
    let err_cb = on_error.clone();
    let error_fn = move |err: cpal::StreamError| {
        if !sf_cb.load(Ordering::SeqCst) {
            err_cb(format!("خطای میکروفون: {err}"));
        }
    };

    let emit_pcm = move |pcm: &[u8]| {
        if pcm.is_empty() {
            return;
        }
        if let Ok(mut buf) = pending.lock() {
            buf.extend_from_slice(pcm);
            while buf.len() >= CHUNK_BYTES {
                let chunk: Vec<u8> = buf.drain(0..CHUNK_BYTES).collect();
                on_level(pcm_rms_level(&chunk));
                on_chunk(chunk);
            }
        }
    };

    let stream_res = match sample_format {
        SampleFormat::I16 => {
            let sf = stop_flag.clone();
            device.build_input_stream(
                &config,
                move |data: &[i16], _| {
                    if sf.load(Ordering::SeqCst) {
                        return;
                    }
                    let mut out = Vec::new();
                    if let Ok(mut rs) = resampler.lock() {
                        rs.push_i16(data, &mut out);
                    }
                    emit_pcm(&out);
                },
                error_fn,
                None,
            )
        }
        SampleFormat::U16 => {
            let sf = stop_flag.clone();
            device.build_input_stream(
                &config,
                move |data: &[u16], _| {
                    if sf.load(Ordering::SeqCst) {
                        return;
                    }
                    let mut out = Vec::new();
                    if let Ok(mut rs) = resampler.lock() {
                        rs.push_u16(data, &mut out);
                    }
                    emit_pcm(&out);
                },
                error_fn,
                None,
            )
        }
        SampleFormat::F32 => {
            let sf = stop_flag.clone();
            device.build_input_stream(
                &config,
                move |data: &[f32], _| {
                    if sf.load(Ordering::SeqCst) {
                        return;
                    }
                    let mut out = Vec::new();
                    if let Ok(mut rs) = resampler.lock() {
                        rs.push_f32(data, &mut out);
                    }
                    emit_pcm(&out);
                },
                error_fn,
                None,
            )
        }
        other => {
            let _ = init_tx.send(Err(format!("فرمت صوتی پشتیبانی نمی‌شود: {other:?}")));
            return;
        }
    };

    let stream = match stream_res {
        Ok(s) => s,
        Err(e) => {
            let _ = init_tx.send(Err(format!("خطا در ساخت جریان ضبط صدا: {e}")));
            return;
        }
    };

    if let Err(e) = stream.play() {
        let _ = init_tx.send(Err(format!("خطا در شروع ضبط صدا: {e}")));
        return;
    }

    let _ = init_tx.send(Ok(()));

    // Keep stream alive until stop signal arrives (16 kHz / SAMPLE_RATE check suppressed if unused).
    let _ = SAMPLE_RATE;
    while !stop_flag.load(Ordering::SeqCst) {
        if stop_rx.recv_timeout(Duration::from_millis(120)).is_ok() {
            break;
        }
    }

    drop(stream);
}
