use std::path::Path;

use serde::{Deserialize, Serialize};
use serde_json::Value;

pub const SAMPLE_RATE: u32 = 16_000;
pub const CHANNELS: u16 = 1;
pub const BYTES_PER_SAMPLE: usize = 2;
pub const CHUNK_DURATION_MS: u32 = 100;
pub const CHUNK_FRAMES: usize = (SAMPLE_RATE * CHUNK_DURATION_MS / 1000) as usize; // 1600
pub const CHUNK_BYTES: usize = CHUNK_FRAMES * (CHANNELS as usize) * BYTES_PER_SAMPLE; // 3200

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct AudioDeviceInfo {
    pub id: String,
    pub label: String,
}

pub fn detect_audio_mime(path: &Path) -> &'static str {
    let ext = path
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();
    match ext.as_str() {
        "wav" => "audio/wav",
        "mp3" => "audio/mp3",
        "mpeg" | "mpga" => "audio/mpeg",
        "m4a" => "audio/m4a",
        "aac" => "audio/aac",
        "ogg" | "oga" => "audio/ogg",
        "opus" => "audio/opus",
        "flac" => "audio/flac",
        "webm" => "audio/webm",
        "aiff" | "aif" => "audio/aiff",
        _ => "audio/wav",
    }
}

/// Normalized perceptual RMS level [0.0, 1.0] for 16-bit LE mono PCM.
pub fn pcm_rms_level(pcm_bytes: &[u8]) -> f32 {
    let count = pcm_bytes.len() / 2;
    if count == 0 {
        return 0.0;
    }
    let step = (count / 800).max(1);
    let mut total = 0.0_f64;
    let mut sampled = 0_usize;
    let mut i = 0_usize;
    while i + 1 < count * 2 {
        let sample = i16::from_le_bytes([pcm_bytes[i], pcm_bytes[i + 1]]) as f64 / 32768.0;
        total += sample * sample;
        sampled += 1;
        i += step * 2;
    }
    if sampled == 0 {
        return 0.0;
    }
    let rms = (total / sampled as f64).sqrt();
    let val = (rms * 3.2).powf(0.7);
    val.clamp(0.0, 1.0) as f32
}

/// Build a standard RIFF WAV container wrapping raw s16le PCM bytes.
pub fn pcm_to_wav_bytes(pcm_bytes: &[u8], sample_rate: u32, channels: u16) -> Vec<u8> {
    let data_len = pcm_bytes.len() as u32;
    let byte_rate = sample_rate * channels as u32 * 2;
    let block_align = channels * 2;
    let mut out = Vec::with_capacity(44 + pcm_bytes.len());
    out.extend_from_slice(b"RIFF");
    out.extend_from_slice(&(36 + data_len).to_le_bytes());
    out.extend_from_slice(b"WAVE");
    out.extend_from_slice(b"fmt ");
    out.extend_from_slice(&16_u32.to_le_bytes());
    out.extend_from_slice(&1_u16.to_le_bytes()); // PCM
    out.extend_from_slice(&channels.to_le_bytes());
    out.extend_from_slice(&sample_rate.to_le_bytes());
    out.extend_from_slice(&byte_rate.to_le_bytes());
    out.extend_from_slice(&block_align.to_le_bytes());
    out.extend_from_slice(&16_u16.to_le_bytes());
    out.extend_from_slice(b"data");
    out.extend_from_slice(&data_len.to_le_bytes());
    out.extend_from_slice(pcm_bytes);
    out
}

/// Streaming mono downmixer + linear resampler targeting 16 kHz s16le PCM.
pub struct PcmResampler {
    in_rate: f64,
    out_rate: f64,
    channels: usize,
    pos: f64,
    pending: Vec<f32>,
}

impl PcmResampler {
    pub fn new(in_rate: u32, channels: u16) -> Self {
        Self {
            in_rate: in_rate.max(1) as f64,
            out_rate: SAMPLE_RATE as f64,
            channels: (channels as usize).max(1),
            pos: 0.0,
            pending: Vec::new(),
        }
    }

    pub fn push_f32(&mut self, interleaved: &[f32], out_pcm_le: &mut Vec<u8>) {
        if interleaved.is_empty() {
            return;
        }
        let ch = self.channels;
        if ch == 1 {
            self.pending.extend_from_slice(interleaved);
        } else {
            let frames = interleaved.len() / ch;
            self.pending.reserve(frames);
            for f in 0..frames {
                let mut sum = 0.0_f32;
                let base = f * ch;
                for c in 0..ch {
                    sum += interleaved[base + c];
                }
                self.pending.push(sum / ch as f32);
            }
        }

        if (self.in_rate - self.out_rate).abs() < 1.0 {
            for &s in &self.pending {
                let q = (s.clamp(-1.0, 1.0) * 32767.0).round() as i16;
                out_pcm_le.extend_from_slice(&q.to_le_bytes());
            }
            self.pending.clear();
            return;
        }

        let ratio = self.in_rate / self.out_rate;
        while self.pos + 1.0 < self.pending.len() as f64 {
            let idx = self.pos.floor() as usize;
            let frac = (self.pos - idx as f64) as f32;
            let a = self.pending[idx];
            let b = self.pending[idx + 1];
            let sample = a + (b - a) * frac;
            let q = (sample.clamp(-1.0, 1.0) * 32767.0).round() as i16;
            out_pcm_le.extend_from_slice(&q.to_le_bytes());
            self.pos += ratio;
        }

        let consumed = self.pos.floor() as usize;
        if consumed > 0 && consumed <= self.pending.len() {
            self.pending.drain(0..consumed);
            self.pos -= consumed as f64;
        }
    }

    pub fn push_i16(&mut self, interleaved: &[i16], out_pcm_le: &mut Vec<u8>) {
        if self.channels == 1 && (self.in_rate - self.out_rate).abs() < 1.0 {
            out_pcm_le.reserve(interleaved.len() * 2);
            for &s in interleaved {
                out_pcm_le.extend_from_slice(&s.to_le_bytes());
            }
            return;
        }
        let converted: Vec<f32> = interleaved.iter().map(|&s| s as f32 / 32768.0).collect();
        self.push_f32(&converted, out_pcm_le);
    }

    pub fn push_u16(&mut self, interleaved: &[u16], out_pcm_le: &mut Vec<u8>) {
        let converted: Vec<f32> = interleaved
            .iter()
            .map(|&s| (s as f32 - 32768.0) / 32768.0)
            .collect();
        self.push_f32(&converted, out_pcm_le);
    }
}

/// Extract PipeWire `Audio/Source` devices from `pw-dump` JSON output.
pub fn parse_pw_dump_sources(raw_json: &str) -> Vec<AudioDeviceInfo> {
    let Ok(Value::Array(arr)) = serde_json::from_str::<Value>(raw_json) else {
        return Vec::new();
    };
    let mut devices = Vec::new();
    let mut seen = std::collections::HashSet::new();
    for obj in arr {
        if obj.get("type").and_then(|v| v.as_str()) != Some("PipeWire:Interface:Node") {
            continue;
        }
        let props = obj
            .get("info")
            .and_then(|i| i.get("props"))
            .and_then(|p| p.as_object());
        let Some(props) = props else { continue };
        if props.get("media.class").and_then(|v| v.as_str()) != Some("Audio/Source") {
            continue;
        }
        let name = props
            .get("node.name")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim();
        if name.is_empty() || !seen.insert(name.to_string()) {
            continue;
        }
        let desc = props
            .get("node.description")
            .or_else(|| props.get("node.nick"))
            .and_then(|v| v.as_str())
            .unwrap_or(name)
            .trim();
        devices.push(AudioDeviceInfo {
            id: name.to_string(),
            label: desc.to_string(),
        });
    }
    devices
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mime_rms_wav_and_pwdump() {
        assert_eq!(detect_audio_mime(Path::new("meeting.MP3")), "audio/mp3");
        assert_eq!(detect_audio_mime(Path::new("voice.m4a")), "audio/m4a");
        assert_eq!(detect_audio_mime(Path::new("clip.opus")), "audio/opus");

        let silence = vec![0_u8; 200];
        assert_eq!(pcm_rms_level(&silence), 0.0);

        let mut loud = Vec::with_capacity(200);
        for _ in 0..100 {
            loud.extend_from_slice(&12_000_i16.to_le_bytes());
        }
        assert!(pcm_rms_level(&loud) > 0.5);

        let wav = pcm_to_wav_bytes(&loud, SAMPLE_RATE, CHANNELS);
        assert!(wav.starts_with(b"RIFF"));
        assert_eq!(wav.len(), 44 + loud.len());

        let sources = parse_pw_dump_sources(
            r#"[{"type":"PipeWire:Interface:Node","info":{"props":{"media.class":"Audio/Source","node.name":"mic1","node.description":"میکروفون لپ‌تاپ"}}}]"#,
        );
        assert_eq!(
            sources,
            vec![AudioDeviceInfo {
                id: "mic1".to_string(),
                label: "میکروفون لپ‌تاپ".to_string()
            }]
        );
    }

    #[test]
    fn resamples_48k_stereo_to_16k_mono() {
        let mut resampler = PcmResampler::new(48_000, 2);
        // 4800 stereo frames = 100ms -> should produce ~1600 mono frames (3200 bytes)
        let mut input = Vec::with_capacity(4800 * 2);
        for i in 0..4800 {
            let v = ((i as f32 * 0.05).sin() * 0.5).clamp(-1.0, 1.0);
            input.push(v);
            input.push(v);
        }
        let mut out = Vec::new();
        resampler.push_f32(&input, &mut out);
        let frames = out.len() / 2;
        assert!(frames >= 1595 && frames <= 1605, "unexpected frame count: {frames}");
    }
}
