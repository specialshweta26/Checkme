//! The computer's own sound for the meeting assistant (docs/MEETINGS.md): what a Zoom or Teams app plays, captured
//! natively so the web page can transcribe both sides of a call, even with headphones.
//!
//! macOS: ScreenCaptureKit system audio (macOS 13+, the user allows Lumio under Screen & System Audio Recording).
//! Windows: WASAPI loopback of the default output device.
//!
//! The page polls `meeting_audio_take` a few times a second and mixes the samples with the microphone in the browser,
//! so recording, clips and uploads stay the same as in a browser tab. Lumio's own sound is left out on macOS.

use base64::Engine;
use serde::Serialize;
use std::sync::mpsc;
use std::sync::{Arc, Mutex};
use std::time::Duration;

/// At most this many seconds wait between polls; older sound is dropped rather than growing without bound.
const MAX_BUFFER_S: usize = 30;

struct Capture {
    stop: mpsc::Sender<()>,
    samples: Arc<Mutex<Vec<f32>>>,
    rate: u32,
}

static CAPTURE: Mutex<Option<Capture>> = Mutex::new(None);

#[derive(Serialize)]
pub struct Chunk {
    /// Samples per second of `pcm`.
    rate: u32,
    /// Mono 16-bit little-endian PCM, base64.
    pcm: String,
    /// Samples in this chunk.
    frames: usize,
}

fn push(buffer: &Arc<Mutex<Vec<f32>>>, rate: u32, mono: impl Iterator<Item = f32>) {
    if let Ok(mut buf) = buffer.lock() {
        buf.extend(mono);
        let cap = rate as usize * MAX_BUFFER_S;
        if buf.len() > cap {
            let extra = buf.len() - cap;
            buf.drain(..extra);
        }
    }
}

/// Mono 16-bit PCM bytes from float samples.
pub fn to_pcm16(samples: &[f32]) -> Vec<u8> {
    let mut out = Vec::with_capacity(samples.len() * 2);
    for s in samples {
        let v = (s.clamp(-1.0, 1.0) * i16::MAX as f32) as i16;
        out.extend_from_slice(&v.to_le_bytes());
    }
    out
}

/// Average interleaved channels into one (Windows devices are often stereo; macOS is asked for one channel).
#[cfg_attr(not(target_os = "windows"), allow(dead_code))]
pub fn downmix(data: &[f32], channels: usize) -> Vec<f32> {
    if channels <= 1 {
        return data.to_vec();
    }
    data.chunks(channels).map(|frame| frame.iter().sum::<f32>() / frame.len() as f32).collect()
}

#[cfg(target_os = "macos")]
mod platform {
    use super::push;
    use screencapturekit::prelude::*;
    use std::sync::mpsc;
    use std::sync::{Arc, Mutex};

    pub const RATE: u32 = 16_000;

    struct Sound(Arc<Mutex<Vec<f32>>>);

    impl SCStreamOutputTrait for Sound {
        fn did_output_sample_buffer(&self, sample: CMSampleBuffer, kind: SCStreamOutputType) {
            if !matches!(kind, SCStreamOutputType::Audio) {
                return;
            }
            if let Ok(list) = sample.audio_buffer_list() {
                // One channel was asked for: the first buffer holds it, as 32-bit floats.
                if let Some(buffer) = (&list).into_iter().next() {
                    let data = buffer.data();
                    push(
                        &self.0,
                        RATE,
                        data.chunks_exact(4).map(|c| f32::from_le_bytes([c[0], c[1], c[2], c[3]])),
                    );
                }
            }
        }
    }

    struct Frames;

    impl SCStreamOutputTrait for Frames {
        fn did_output_sample_buffer(&self, _sample: CMSampleBuffer, _kind: SCStreamOutputType) {}
    }

    pub fn run(samples: Arc<Mutex<Vec<f32>>>, stop: mpsc::Receiver<()>, ready: mpsc::Sender<Result<u32, String>>) {
        let denied = "Allow Lumio to record this computer's sound: System Settings → Privacy & Security → Screen & System Audio Recording, turn on Lumio, then quit and reopen Lumio.";
        let content = match SCShareableContent::get() {
            Ok(c) => c,
            Err(_) => {
                let _ = ready.send(Err(denied.into()));
                return;
            }
        };
        let Some(display) = content.displays().into_iter().next() else {
            let _ = ready.send(Err("No display was found to capture sound from.".into()));
            return;
        };
        let filter = match SCContentFilter::create().with_display(&display).with_excluding_windows(&[]).build() {
            Ok(f) => f,
            Err(e) => {
                let _ = ready.send(Err(format!("Couldn't start capturing sound: {e}")));
                return;
            }
        };
        // The stream needs a picture; keep it tiny. Lumio's own sound is left out.
        let config = SCStreamConfiguration::new()
            .with_width(2)
            .with_height(2)
            .with_captures_audio(true)
            .with_sample_rate(RATE as i32)
            .with_channel_count(1)
            .with_excludes_current_process_audio(true);
        let mut stream = match SCStream::new(&filter, &config) {
            Ok(s) => s,
            Err(e) => {
                let _ = ready.send(Err(format!("Couldn't start capturing sound: {e}")));
                return;
            }
        };
        let added = stream
            .add_output_handler(Frames, SCStreamOutputType::Screen)
            .and_then(|_| stream.add_output_handler(Sound(samples), SCStreamOutputType::Audio));
        if added.is_err() {
            let _ = ready.send(Err("This Mac can't capture system sound. It needs macOS 13 or later.".into()));
            return;
        }
        if stream.start_capture().is_err() {
            let _ = ready.send(Err(denied.into()));
            return;
        }
        let _ = ready.send(Ok(RATE));
        let _ = stop.recv();
        let _ = stream.stop_capture();
    }
}

#[cfg(target_os = "windows")]
mod platform {
    use super::{downmix, push};
    use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
    use std::sync::mpsc;
    use std::sync::{Arc, Mutex};

    pub fn run(samples: Arc<Mutex<Vec<f32>>>, stop: mpsc::Receiver<()>, ready: mpsc::Sender<Result<u32, String>>) {
        let host = cpal::default_host();
        let Some(device) = host.default_output_device() else {
            let _ = ready.send(Err("No speakers or headphones were found to capture sound from.".into()));
            return;
        };
        let config = match device.default_output_config() {
            Ok(c) => c,
            Err(e) => {
                let _ = ready.send(Err(format!("Couldn't read the sound device: {e}")));
                return;
            }
        };
        let rate = u32::from(config.sample_rate());
        let channels = config.channels() as usize;
        let err = |e| eprintln!("meeting audio: {e}");
        // Building an input stream on an output device records what it plays (WASAPI loopback).
        let stream = match config.sample_format() {
            cpal::SampleFormat::F32 => {
                let buf = samples.clone();
                device.build_input_stream(
                    config.into(),
                    move |data: &[f32], _: &_| push(&buf, rate, downmix(data, channels).into_iter()),
                    err,
                    None,
                )
            }
            cpal::SampleFormat::I16 => {
                let buf = samples.clone();
                device.build_input_stream(
                    config.into(),
                    move |data: &[i16], _: &_| {
                        let floats: Vec<f32> = data.iter().map(|s| *s as f32 / i16::MAX as f32).collect();
                        push(&buf, rate, downmix(&floats, channels).into_iter())
                    },
                    err,
                    None,
                )
            }
            other => {
                let _ = ready.send(Err(format!("This sound device's format ({other:?}) isn't supported.")));
                return;
            }
        };
        let stream = match stream {
            Ok(s) => s,
            Err(e) => {
                let _ = ready.send(Err(format!("Couldn't start capturing sound: {e}")));
                return;
            }
        };
        if let Err(e) = stream.play() {
            let _ = ready.send(Err(format!("Couldn't start capturing sound: {e}")));
            return;
        }
        let _ = ready.send(Ok(rate));
        let _ = stop.recv();
        drop(stream);
    }
}

#[cfg(not(any(target_os = "macos", target_os = "windows")))]
mod platform {
    use std::sync::mpsc;
    use std::sync::{Arc, Mutex};

    pub fn run(_samples: Arc<Mutex<Vec<f32>>>, _stop: mpsc::Receiver<()>, ready: mpsc::Sender<Result<u32, String>>) {
        let _ = ready.send(Err("Capturing this computer's sound isn't available on this system.".into()));
    }
}

/// Start capturing the computer's sound. Returns the sample rate. Starting again while running keeps the one capture.
#[tauri::command]
pub async fn meeting_audio_start() -> Result<u32, String> {
    {
        let guard = CAPTURE.lock().map_err(|_| "busy")?;
        if let Some(c) = guard.as_ref() {
            return Ok(c.rate);
        }
    }
    let samples = Arc::new(Mutex::new(Vec::new()));
    let (stop_tx, stop_rx) = mpsc::channel();
    let (ready_tx, ready_rx) = mpsc::channel();
    let buf = samples.clone();
    std::thread::Builder::new()
        .name("meeting-audio".into())
        .spawn(move || platform::run(buf, stop_rx, ready_tx))
        .map_err(|e| e.to_string())?;
    let rate = tauri::async_runtime::spawn_blocking(move || ready_rx.recv_timeout(Duration::from_secs(20)))
        .await
        .map_err(|e| e.to_string())?
        .map_err(|_| "Capturing this computer's sound didn't start in time.".to_string())??;
    *CAPTURE.lock().map_err(|_| "busy")? = Some(Capture { stop: stop_tx, samples, rate });
    Ok(rate)
}

/// The sound captured since the last call.
#[tauri::command]
pub fn meeting_audio_take() -> Result<Chunk, String> {
    let guard = CAPTURE.lock().map_err(|_| "busy")?;
    let Some(c) = guard.as_ref() else {
        return Err("Not capturing.".into());
    };
    let taken: Vec<f32> = c.samples.lock().map(|mut b| std::mem::take(&mut *b)).unwrap_or_default();
    Ok(Chunk {
        rate: c.rate,
        frames: taken.len(),
        pcm: base64::engine::general_purpose::STANDARD.encode(to_pcm16(&taken)),
    })
}

/// Stop capturing. Safe to call when nothing is running.
#[tauri::command]
pub fn meeting_audio_stop() {
    if let Ok(mut guard) = CAPTURE.lock() {
        if let Some(c) = guard.take() {
            let _ = c.stop.send(());
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn downmix_averages_channels() {
        assert_eq!(downmix(&[1.0, 0.0, 0.5, 0.5], 2), vec![0.5, 0.5]);
        assert_eq!(downmix(&[0.25, -0.25], 1), vec![0.25, -0.25]);
    }

    #[test]
    fn pcm16_clamps_and_is_little_endian() {
        let bytes = to_pcm16(&[0.0, 1.0, -2.0]);
        assert_eq!(bytes.len(), 6);
        assert_eq!(i16::from_le_bytes([bytes[2], bytes[3]]), i16::MAX);
        assert_eq!(i16::from_le_bytes([bytes[4], bytes[5]]), -i16::MAX);
    }

    #[test]
    fn the_buffer_keeps_only_the_latest_sound() {
        let buf = Arc::new(Mutex::new(Vec::new()));
        push(&buf, 10, (0..1000).map(|i| i as f32));
        let kept = buf.lock().unwrap();
        assert_eq!(kept.len(), 10 * MAX_BUFFER_S);
        assert_eq!(*kept.last().unwrap(), 999.0);
    }
}
